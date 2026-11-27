"""Website audit engine — status, latency, TLS, headers, links, SEO, a11y."""

from __future__ import annotations

import asyncio
import re
import socket
import ssl
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .config import AUDIT_MAX_LINKS, AUDIT_TIMEOUT_S, USER_AGENT

SECURITY_HEADERS = {
    "strict-transport-security": {
        "title": "HTTP Strict Transport Security (HSTS)",
        "severity": "warn",
        "remediation": "Send `Strict-Transport-Security: max-age=31536000; includeSubDomains` on every HTTPS response.",
    },
    "content-security-policy": {
        "title": "Content-Security-Policy",
        "severity": "warn",
        "remediation": "Add a Content-Security-Policy that defaults to 'self' and allow-lists only the scripts you need. Avoid 'unsafe-inline' and 'unsafe-eval'.",
    },
    "x-content-type-options": {
        "title": "X-Content-Type-Options",
        "severity": "warn",
        "remediation": "Send `X-Content-Type-Options: nosniff` to block MIME sniffing.",
    },
    "x-frame-options": {
        "title": "X-Frame-Options / frame-ancestors",
        "severity": "info",
        "remediation": "Send `X-Frame-Options: DENY` (or a CSP `frame-ancestors` directive) to prevent clickjacking.",
    },
    "referrer-policy": {
        "title": "Referrer-Policy",
        "severity": "info",
        "remediation": "Send `Referrer-Policy: strict-origin-when-cross-origin` (or stricter).",
    },
    "permissions-policy": {
        "title": "Permissions-Policy",
        "severity": "info",
        "remediation": "Send a Permissions-Policy that disables unused browser features (camera, microphone, geolocation, etc.).",
    },
}


def normalize_url(raw: str) -> str:
    url = raw.strip()
    if not url:
        raise ValueError("URL is required")
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid URL: {raw}")
    return url


def _finding(
    fid: str,
    category: str,
    severity: str,
    title: str,
    detail: str,
    evidence: str | None = None,
    remediation: str | None = None,
) -> dict[str, Any]:
    return {
        "id": fid,
        "category": category,
        "severity": severity,
        "title": title,
        "detail": detail,
        "evidence": evidence,
        "remediation": remediation,
    }


def score_findings(findings: list[dict[str, Any]]) -> int:
    score = 100
    for f in findings:
        sev = f.get("severity")
        if sev == "critical":
            score -= 18
        elif sev == "warn":
            score -= 8
        elif sev == "info":
            score -= 2
    return max(0, min(100, score))


def summarize(findings: list[dict[str, Any]], url: str, status: int | None) -> str:
    crit = sum(1 for f in findings if f["severity"] == "critical")
    warn = sum(1 for f in findings if f["severity"] == "warn")
    ok = sum(1 for f in findings if f["severity"] == "pass")
    bits = [f"{url} returned {status if status is not None else 'no response'}."]
    if crit:
        bits.append(f"{crit} critical issue{'s' if crit != 1 else ''}.")
    if warn:
        bits.append(f"{warn} warning{'s' if warn != 1 else ''}.")
    bits.append(f"{ok} check{'s' if ok != 1 else ''} passed.")
    return " ".join(bits)


def diff_audits(previous: dict[str, Any] | None, current: dict[str, Any]) -> dict[str, Any]:
    if not previous:
        return {"has_previous": False, "new": [], "resolved": [], "regressed": [], "unchanged": []}
    prev_map = {f["id"]: f for f in previous.get("findings") or []}
    curr_map = {f["id"]: f for f in current.get("findings") or []}
    new, resolved, regressed, unchanged = [], [], [], []
    rank = {"pass": 0, "info": 1, "warn": 2, "critical": 3}
    for fid, f in curr_map.items():
        if fid not in prev_map:
            new.append(f)
        else:
            old = prev_map[fid]
            if rank.get(f["severity"], 0) > rank.get(old["severity"], 0):
                regressed.append({"from": old, "to": f})
            elif f["severity"] == old["severity"]:
                unchanged.append(f)
            else:
                resolved.append({"from": old, "to": f})
    for fid, f in prev_map.items():
        if fid not in curr_map and f["severity"] != "pass":
            resolved.append({"from": f, "to": None})
    return {
        "has_previous": True,
        "previous_id": previous.get("id"),
        "previous_score": previous.get("score"),
        "score_delta": (current.get("score") or 0) - (previous.get("score") or 0),
        "new": new,
        "resolved": resolved,
        "regressed": regressed,
        "unchanged": unchanged,
    }


async def run_audit(url: str) -> dict[str, Any]:
    url = normalize_url(url)
    findings: list[dict[str, Any]] = []
    meta: dict[str, Any] = {"final_url": url, "timings_ms": {}}
    started = time.perf_counter()
    html = ""
    headers: dict[str, str] = {}
    status: int | None = None
    soup: BeautifulSoup | None = None

    async with httpx.AsyncClient(
        timeout=AUDIT_TIMEOUT_S,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"},
        verify=True,
    ) as client:
        t0 = time.perf_counter()
        try:
            resp = await client.get(url)
            status = resp.status_code
            html = resp.text or ""
            headers = {k.lower(): v for k, v in resp.headers.items()}
            meta["final_url"] = str(resp.url)
            meta["http_version"] = str(resp.http_version)
            meta["redirects"] = [str(r.url) for r in resp.history]
            meta["content_type"] = headers.get("content-type")
            meta["content_length"] = len(resp.content)
            findings.append(
                _finding(
                    "http.status",
                    "availability",
                    "pass" if 200 <= status < 400 else "critical",
                    f"HTTP {status}",
                    f"The document at {resp.url} responded with status {status}.",
                    evidence=f"status={status}",
                    remediation=None
                    if 200 <= status < 400
                    else "Investigate the origin, reverse proxy, or DNS until the URL returns 2xx/3xx.",
                )
            )
        except httpx.HTTPError as exc:
            findings.append(
                _finding(
                    "http.status",
                    "availability",
                    "critical",
                    "Request failed",
                    f"Could not fetch {url}: {exc}",
                    remediation="Check DNS, TLS, firewalls, and that the site is online.",
                )
            )
        meta["timings_ms"]["document"] = int((time.perf_counter() - t0) * 1000)
        meta["latency_ms"] = meta["timings_ms"]["document"]

        if 200 <= (status or 0) < 400 and html:
            soup = BeautifulSoup(html, "html.parser")

        tls_findings, tls_meta = await asyncio.to_thread(_inspect_tls, meta["final_url"])
        findings.extend(tls_findings)
        meta["tls"] = tls_meta

        findings.extend(_inspect_security_headers(headers, urlparse(meta["final_url"]).scheme))
        findings.extend(_inspect_caching(headers, meta["timings_ms"]["document"]))

        robots_findings, robots_meta = await _inspect_robots(client, meta["final_url"])
        findings.extend(robots_findings)
        meta["robots"] = robots_meta

        if soup is not None:
            findings.extend(_inspect_seo(soup, meta["final_url"]))
            findings.extend(_inspect_opengraph(soup))
            findings.extend(_inspect_a11y(soup))
            link_findings, link_meta = await _inspect_links(client, soup, meta["final_url"])
            findings.extend(link_findings)
            meta["links"] = link_meta

    meta["timings_ms"]["total"] = int((time.perf_counter() - started) * 1000)
    return {
        "url": url,
        "status_code": status,
        "score": score_findings(findings),
        "summary": summarize(findings, url, status),
        "findings": findings,
        "meta": meta,
    }


def _inspect_tls(url: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    parsed = urlparse(url)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    info: dict[str, Any] = {"host": host, "port": port, "scheme": parsed.scheme}
    findings: list[dict[str, Any]] = []
    if parsed.scheme != "https":
        findings.append(
            _finding(
                "tls.https",
                "tls",
                "critical",
                "Site is not served over HTTPS",
                f"{url} uses {parsed.scheme}. Browsers will treat this as insecure.",
                remediation="Terminate TLS (Let's Encrypt, etc.) and redirect all HTTP traffic to HTTPS.",
            )
        )
        return findings, info
    if not host:
        return findings, info
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, port), timeout=AUDIT_TIMEOUT_S) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                cert = ssock.getpeercert()
                info["cipher"] = ssock.cipher()
                info["tls_version"] = ssock.version()
        not_after = cert.get("notAfter") if cert else None
        not_before = cert.get("notBefore") if cert else None
        subject = {}
        if cert:
            for part in cert.get("subject", ()):
                for k, v in part:
                    subject[k] = v
            sans = [v for typ, v in cert.get("subjectAltName", ()) if typ == "DNS"]
            info["subject"] = subject
            info["sans"] = sans
            info["issuer"] = {k: v for part in cert.get("issuer", ()) for k, v in part}
            info["not_before"] = not_before
            info["not_after"] = not_after
        expiry = None
        if not_after:
            expiry = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
            days = (expiry - datetime.now(timezone.utc)).days
            info["days_remaining"] = days
            if days < 0:
                sev, title, detail = "critical", "TLS certificate expired", f"Certificate expired {-days} day(s) ago ({not_after})."
            elif days < 14:
                sev, title, detail = "critical", "TLS certificate expires very soon", f"Certificate expires in {days} day(s) ({not_after})."
            elif days < 30:
                sev, title, detail = "warn", "TLS certificate expires within 30 days", f"Certificate expires in {days} day(s) ({not_after})."
            else:
                sev, title, detail = "pass", "TLS certificate is valid", f"Certificate is valid for another {days} day(s) (until {not_after})."
            findings.append(
                _finding(
                    "tls.expiry",
                    "tls",
                    sev,
                    title,
                    detail,
                    evidence=f"notAfter={not_after}",
                    remediation=None if sev == "pass" else "Renew the certificate and confirm auto-renewal is working (e.g. certbot/ACME).",
                )
            )
        findings.append(
            _finding(
                "tls.https",
                "tls",
                "pass",
                f"HTTPS with {info.get('tls_version') or 'TLS'}",
                f"Handshake succeeded using {info.get('tls_version')} cipher {info.get('cipher')}.",
            )
        )
    except ssl.SSLCertVerificationError as exc:
        findings.append(
            _finding(
                "tls.verify",
                "tls",
                "critical",
                "TLS certificate failed verification",
                str(exc),
                remediation="Install a certificate that matches this hostname, issued by a trusted CA, and include any required intermediates.",
            )
        )
    except OSError as exc:
        findings.append(
            _finding(
                "tls.handshake",
                "tls",
                "critical",
                "TLS handshake failed",
                f"Could not complete TLS handshake with {host}:{port}: {exc}",
                remediation="Check that port 443 is open and the certificate/SNI configuration is correct.",
            )
        )
    return findings, info


def _inspect_security_headers(headers: dict[str, str], scheme: str) -> list[dict[str, Any]]:
    findings = []
    csp = headers.get("content-security-policy", "")
    for key, spec in SECURITY_HEADERS.items():
        # frame-ancestors can stand in for X-Frame-Options
        present = key in headers or (
            key == "x-frame-options" and "frame-ancestors" in csp.lower()
        )
        if key == "strict-transport-security" and scheme != "https":
            findings.append(
                _finding(
                    f"headers.{key}",
                    "headers",
                    "info",
                    "HSTS skipped (not HTTPS)",
                    "HSTS only applies to HTTPS responses.",
                )
            )
            continue
        if present:
            evidence = headers.get(key) or f"CSP provides frame-ancestors: {csp[:200]}"
            findings.append(
                _finding(
                    f"headers.{key}",
                    "headers",
                    "pass",
                    f"{spec['title']} present",
                    f"The response includes {spec['title']}.",
                    evidence=evidence,
                )
            )
        else:
            findings.append(
                _finding(
                    f"headers.{key}",
                    "headers",
                    spec["severity"],
                    f"Missing {spec['title']}",
                    f"The document response does not include the `{key}` header.",
                    remediation=spec["remediation"],
                )
            )
    server = headers.get("server")
    if server and re.search(r"(\d+\.)+\d+", server):
        findings.append(
            _finding(
                "headers.server-banner",
                "headers",
                "info",
                "Server banner exposes a version",
                "The Server header includes a version string, which helps attackers target known CVEs.",
                evidence=server,
                remediation="Trim the Server header to a generic product name, or remove it.",
            )
        )
    return findings


def _inspect_caching(headers: dict[str, str], latency_ms: int) -> list[dict[str, Any]]:
    findings = []
    if latency_ms >= 2000:
        findings.append(
            _finding(
                "perf.latency",
                "performance",
                "warn",
                f"Slow document response ({latency_ms} ms)",
                "Time-to-first-byte for the HTML document exceeded 2 seconds.",
                evidence=f"latency_ms={latency_ms}",
                remediation="Check origin CPU, database queries, and CDN caching for the HTML document.",
            )
        )
    elif latency_ms >= 800:
        findings.append(
            _finding(
                "perf.latency",
                "performance",
                "info",
                f"Document latency is {latency_ms} ms",
                "Response was acceptable but not fast. A CDN or edge cache often brings this under 400 ms.",
                evidence=f"latency_ms={latency_ms}",
            )
        )
    else:
        findings.append(
            _finding(
                "perf.latency",
                "performance",
                "pass",
                f"Document served in {latency_ms} ms",
                "Time-to-first-byte for the HTML document looks healthy.",
                evidence=f"latency_ms={latency_ms}",
            )
        )
    return findings


async def _inspect_robots(client: httpx.AsyncClient, page_url: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    parsed = urlparse(page_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    robots_url = origin + "/robots.txt"
    info: dict[str, Any] = {"robots_url": robots_url}
    findings: list[dict[str, Any]] = []
    try:
        resp = await client.get(robots_url)
        info["robots_status"] = resp.status_code
        text = resp.text if resp.status_code == 200 else ""
        info["robots_txt"] = text[:4000]
        if resp.status_code == 200 and text.strip():
            findings.append(
                _finding(
                    "robots.present",
                    "robots",
                    "pass",
                    "robots.txt is present",
                    f"{robots_url} returned HTTP 200.",
                    evidence=text[:400],
                )
            )
        else:
            findings.append(
                _finding(
                    "robots.present",
                    "robots",
                    "info",
                    "No robots.txt",
                    f"{robots_url} returned HTTP {resp.status_code}. Search engines will assume the site is crawlable.",
                    remediation="Publish a robots.txt that points to your sitemap and documents any disallowed paths.",
                )
            )
        sitemaps = [
            line.split(":", 1)[1].strip()
            for line in text.splitlines()
            if line.lower().startswith("sitemap:")
        ]
        if not sitemaps:
            sitemaps = [origin + "/sitemap.xml"]
            guessed = True
        else:
            guessed = False
        info["sitemaps"] = sitemaps
        sitemap_ok = False
        for sm in sitemaps[:3]:
            try:
                sr = await client.get(sm)
                info.setdefault("sitemap_checks", []).append({"url": sm, "status": sr.status_code})
                if sr.status_code == 200 and ("<urlset" in sr.text or "<sitemapindex" in sr.text or "<Urlset" in sr.text):
                    sitemap_ok = True
                    info["sitemap_url"] = sm
                    break
            except httpx.HTTPError:
                continue
        if sitemap_ok:
            findings.append(
                _finding(
                    "robots.sitemap",
                    "robots",
                    "pass",
                    "Sitemap is reachable",
                    f"Found a valid XML sitemap at {info.get('sitemap_url')}.",
                )
            )
        else:
            findings.append(
                _finding(
                    "robots.sitemap",
                    "robots",
                    "info",
                    "Sitemap not found",
                    "No valid XML sitemap was discovered"
                    + (" in robots.txt." if not guessed else " at /sitemap.xml."),
                    remediation="Publish a sitemap.xml and reference it from robots.txt with a Sitemap: line.",
                )
            )
    except httpx.HTTPError as exc:
        findings.append(
            _finding(
                "robots.present",
                "robots",
                "info",
                "Could not fetch robots.txt",
                str(exc),
            )
        )
    return findings, info


def _inspect_seo(soup: BeautifulSoup, page_url: str) -> list[dict[str, Any]]:
    findings = []
    title = soup.title.string.strip() if soup.title and soup.title.string else ""
    if title:
        sev = "pass" if 10 <= len(title) <= 65 else "info"
        findings.append(
            _finding(
                "seo.title",
                "seo",
                sev,
                "Title tag present" if sev == "pass" else "Title tag is present but unusually short or long",
                f"The document title is {len(title)} characters.",
                evidence=title,
                remediation=None if sev == "pass" else "Keep titles roughly 15–60 characters and unique per page.",
            )
        )
    else:
        findings.append(
            _finding(
                "seo.title",
                "seo",
                "warn",
                "Missing <title>",
                "The document has no title element, which hurts SEO and tab accessibility.",
                remediation="Add a unique, descriptive <title> to every page.",
            )
        )
    desc = _meta(soup, "name", "description")
    if desc:
        sev = "pass" if 50 <= len(desc) <= 170 else "info"
        findings.append(
            _finding(
                "seo.description",
                "seo",
                sev,
                "Meta description present",
                f"Description is {len(desc)} characters.",
                evidence=desc,
            )
        )
    else:
        findings.append(
            _finding(
                "seo.description",
                "seo",
                "warn",
                "Missing meta description",
                "No name=description meta tag was found.",
                remediation="Add a 50–160 character meta description that summarizes the page.",
            )
        )
    canonical = None
    tag = soup.find("link", rel=lambda v: v and "canonical" in [x.lower() for x in (v if isinstance(v, list) else [v])])
    if tag and tag.get("href"):
        canonical = tag["href"]
    if canonical:
        findings.append(
            _finding(
                "seo.canonical",
                "seo",
                "pass",
                "Canonical URL present",
                "A rel=canonical link was found.",
                evidence=canonical,
            )
        )
    else:
        findings.append(
            _finding(
                "seo.canonical",
                "seo",
                "info",
                "No canonical URL",
                "A rel=canonical tag helps prevent duplicate-content issues.",
                remediation=f"Add <link rel=\"canonical\" href=\"{page_url}\">.",
            )
        )
    viewport = _meta(soup, "name", "viewport")
    findings.append(
        _finding(
            "seo.viewport",
            "seo",
            "pass" if viewport else "warn",
            "Viewport meta present" if viewport else "Missing viewport meta tag",
            "Mobile browsers need a viewport tag to render the layout correctly."
            if not viewport
            else "Viewport meta tag is set.",
            evidence=viewport,
            remediation=None if viewport else 'Add <meta name="viewport" content="width=device-width, initial-scale=1">.',
        )
    )
    charset = None
    if soup.find("meta", charset=True):
        charset = soup.find("meta", charset=True).get("charset")
    elif _meta(soup, "http-equiv", "content-type"):
        charset = _meta(soup, "http-equiv", "content-type")
    findings.append(
        _finding(
            "seo.charset",
            "seo",
            "pass" if charset else "info",
            "Charset declared" if charset else "No charset declaration",
            "A charset declaration prevents mojibake and some XSS via UTF-7.",
            evidence=charset,
            remediation=None if charset else 'Add <meta charset="utf-8"> as early as possible in <head>.',
        )
    )
    h1s = [h.get_text(" ", strip=True) for h in soup.find_all("h1")]
    if len(h1s) == 1:
        findings.append(_finding("seo.h1", "seo", "pass", "Single H1 present", "The page has exactly one H1.", evidence=h1s[0][:200]))
    elif len(h1s) == 0:
        findings.append(
            _finding(
                "seo.h1",
                "seo",
                "warn",
                "No H1 heading",
                "The page has no H1, which weakens the document outline for users and search engines.",
                remediation="Add one H1 that describes the page's primary topic.",
            )
        )
    else:
        findings.append(
            _finding(
                "seo.h1",
                "seo",
                "info",
                f"Multiple H1 headings ({len(h1s)})",
                "More than one H1 can dilute the page outline.",
                evidence=" | ".join(h1s[:5]),
            )
        )
    return findings


def _inspect_opengraph(soup: BeautifulSoup) -> list[dict[str, Any]]:
    keys = ["og:title", "og:description", "og:image", "og:url", "og:type"]
    present = {k: _meta(soup, "property", k) or _meta(soup, "name", k) for k in keys}
    found = [k for k, v in present.items() if v]
    missing = [k for k, v in present.items() if not v]
    twitter = _meta(soup, "name", "twitter:card")
    evidence = ", ".join(f"{k}={present[k][:80]}" for k in found)
    if len(found) >= 4:
        sev, title, detail = "pass", "Open Graph tags look complete", f"Found {len(found)}/5 core og: tags."
    elif found:
        sev, title, detail = "info", "Incomplete Open Graph tags", f"Missing {', '.join(missing)}."
    else:
        sev, title, detail = "info", "No Open Graph tags", "Link previews on social networks will fall back to generic metadata."
    findings = [
        _finding(
            "og.core",
            "opengraph",
            sev,
            title,
            detail,
            evidence=evidence or None,
            remediation=None if sev == "pass" else "Add og:title, og:description, og:image, og:url, and og:type in <head>.",
        )
    ]
    findings.append(
        _finding(
            "og.twitter",
            "opengraph",
            "pass" if twitter else "info",
            "Twitter card present" if twitter else "No twitter:card tag",
            f"twitter:card={twitter}" if twitter else "Add twitter:card (usually 'summary_large_image') for richer previews.",
            evidence=twitter,
        )
    )
    return findings


def _inspect_a11y(soup: BeautifulSoup) -> list[dict[str, Any]]:
    findings = []
    html_tag = soup.find("html")
    lang = html_tag.get("lang") if html_tag else None
    findings.append(
        _finding(
            "a11y.lang",
            "a11y",
            "pass" if lang else "warn",
            "html lang is set" if lang else "Missing html lang attribute",
            f"lang=\"{lang}\"" if lang else "Screen readers use the lang attribute to choose a voice.",
            evidence=lang,
            remediation=None if lang else 'Set <html lang="en"> (or the correct language code).',
        )
    )
    images = soup.find_all("img")
    missing_alt = [img for img in images if img.get("alt") is None]
    empty_alt = [img for img in images if img.get("alt") == ""]
    if images and missing_alt:
        findings.append(
            _finding(
                "a11y.img-alt",
                "a11y",
                "warn",
                f"{len(missing_alt)} image(s) missing alt",
                f"{len(missing_alt)} of {len(images)} <img> tags have no alt attribute.",
                evidence=", ".join((img.get("src") or "")[:80] for img in missing_alt[:6]),
                remediation="Add descriptive alt text. Use alt=\"\" only for decorative images.",
            )
        )
    else:
        findings.append(
            _finding(
                "a11y.img-alt",
                "a11y",
                "pass",
                "Image alt attributes look ok",
                f"{len(images)} image(s) checked; {len(empty_alt)} marked decorative with empty alt.",
            )
        )
    inputs = [
        i
        for i in soup.find_all(["input", "select", "textarea"])
        if (i.get("type") or "text").lower() not in {"hidden", "submit", "button", "image", "reset"}
    ]
    unlabeled = []
    for control in inputs:
        cid = control.get("id")
        has_label = bool(control.get("aria-label") or control.get("aria-labelledby") or control.get("title"))
        if cid and soup.find("label", attrs={"for": cid}):
            has_label = True
        if control.find_parent("label"):
            has_label = True
        if not has_label:
            unlabeled.append(cid or control.get("name") or control.get("type") or "input")
    if unlabeled:
        findings.append(
            _finding(
                "a11y.labels",
                "a11y",
                "warn",
                f"{len(unlabeled)} form control(s) lack labels",
                "Inputs without a <label>, aria-label, or aria-labelledby are hard to use with a screen reader.",
                evidence=", ".join(map(str, unlabeled[:8])),
                remediation="Associate every form control with a visible <label>.",
            )
        )
    elif inputs:
        findings.append(_finding("a11y.labels", "a11y", "pass", "Form controls are labeled", f"{len(inputs)} form control(s) have a label or accessible name."))
    buttons = soup.find_all("button")
    nameless = []
    for b in buttons:
        name = b.get_text(" ", strip=True) or b.get("aria-label") or b.get("title")
        if not name:
            nameless.append(str(b.get("class") or b.get("id") or "button"))
    if nameless:
        findings.append(
            _finding(
                "a11y.buttons",
                "a11y",
                "warn",
                f"{len(nameless)} button(s) have no accessible name",
                "Icon-only buttons need an aria-label.",
                evidence=", ".join(nameless[:8]),
                remediation="Give every <button> visible text or an aria-label.",
            )
        )
    headings = [(int(t.name[1]), t.get_text(" ", strip=True)[:80]) for t in soup.find_all(re.compile(r"^h[1-6]$"))]
    skipped = False
    last = 0
    for level, _ in headings:
        if last and level > last + 1:
            skipped = True
            break
        last = level
    if skipped:
        findings.append(
            _finding(
                "a11y.heading-order",
                "a11y",
                "info",
                "Heading levels skip",
                "The heading outline jumps a level (for example h2 to h4), which confuses assistive tech.",
                evidence=" > ".join(f"h{l}" for l, _ in headings[:12]),
                remediation="Keep heading levels sequential — don't skip from h2 to h4.",
            )
        )
    elif headings:
        findings.append(
            _finding(
                "a11y.heading-order",
                "a11y",
                "pass",
                "Heading order looks sequential",
                f"{len(headings)} heading(s) checked.",
            )
        )
    iframes = [i for i in soup.find_all("iframe") if not i.get("title") and not i.get("aria-label")]
    if iframes:
        findings.append(
            _finding(
                "a11y.iframe-title",
                "a11y",
                "warn",
                f"{len(iframes)} iframe(s) missing a title",
                "Iframes need a title so users can decide whether to enter them.",
                remediation="Add title=\"...\" to every <iframe>.",
            )
        )
    return findings


async def _inspect_links(
    client: httpx.AsyncClient, soup: BeautifulSoup, page_url: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    parsed_page = urlparse(page_url)
    hrefs: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        abs_url = urljoin(page_url, href)
        if urlparse(abs_url).scheme in {"http", "https"}:
            hrefs.append(abs_url)
    # Dedup, prefer same-origin first
    unique: list[str] = []
    seen: set[str] = set()
    same, other = [], []
    for h in hrefs:
        key = h.split("#", 1)[0]
        if key in seen:
            continue
        seen.add(key)
        if urlparse(key).netloc == parsed_page.netloc:
            same.append(key)
        else:
            other.append(key)
    unique = (same + other)[:AUDIT_MAX_LINKS]
    results: list[dict[str, Any]] = []
    sem = asyncio.Semaphore(8)

    async def check(link: str) -> None:
        async with sem:
            try:
                resp = await client.head(link)
                # Some hosts dislike HEAD
                if resp.status_code in {405, 501, 403} or resp.status_code >= 400:
                    resp = await client.get(link)
                results.append({"url": link, "status": resp.status_code, "ok": 200 <= resp.status_code < 400})
            except httpx.HTTPError as exc:
                results.append({"url": link, "status": None, "ok": False, "error": str(exc)})

    await asyncio.gather(*(check(u) for u in unique))
    broken = [r for r in results if not r["ok"]]
    findings = []
    if not unique:
        findings.append(_finding("links.none", "links", "info", "No crawlable links found", "The document has no http(s) anchors to check."))
    elif broken:
        evidence = ", ".join(f"{r['url']} ({r.get('status') or r.get('error')})" for r in broken[:8])
        findings.append(
            _finding(
                "links.broken",
                "links",
                "warn" if len(broken) < 5 else "critical",
                f"{len(broken)} broken link(s) of {len(results)} checked",
                "Some anchors on this page did not return a successful HTTP status.",
                evidence=evidence,
                remediation="Update or remove the broken hrefs. Confirm redirects are intentional.",
            )
        )
    else:
        findings.append(
            _finding(
                "links.broken",
                "links",
                "pass",
                f"All {len(results)} checked links responded OK",
                "Sampled same-origin first, then external anchors.",
            )
        )
    info = {
        "discovered": len(seen),
        "checked": len(results),
        "broken": broken,
        "sample": results,
    }
    return findings, info


def _meta(soup: BeautifulSoup, attr: str, value: str) -> str | None:
    tag = soup.find("meta", attrs={attr: re.compile(rf"^{re.escape(value)}$", re.I)})
    if tag and tag.get("content"):
        return str(tag["content"]).strip()
    return None
