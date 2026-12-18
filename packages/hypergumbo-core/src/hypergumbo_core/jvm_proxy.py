# SPDX-License-Identifier: AGPL-3.0-or-later
"""The user's proxy, said the way a JVM takes it.

A JVM does not read ``https_proxy``: behind a proxy, coursier and a Gradle or
Maven build hang or fail to resolve a host while every other program works. The
proxy variables are translated into ``JAVA_TOOL_OPTIONS``, which every JVM a
program starts reads too. A proxy the user already named there is kept. Which
certificate authority to trust stays the user's to say.
"""
from __future__ import annotations

from typing import Dict, List, Mapping, Optional
from urllib.parse import urlsplit


def _first(environ: Mapping[str, str], *names: str) -> Optional[str]:
    for name in names:
        value = environ.get(name)
        if value:
            return value
    return None


def proxy_endpoints(environ: Mapping[str, str]) -> Dict[str, "tuple[str, int]"]:
    """``{"https": (host, port), "http": (host, port)}`` from the proxy variables set."""
    endpoints: Dict[str, "tuple[str, int]"] = {}
    for scheme in ("https", "http"):
        url = _first(environ, f"{scheme}_proxy", f"{scheme.upper()}_PROXY")
        if not url:
            continue
        parts = urlsplit(url if "://" in url else f"http://{url}")
        if parts.hostname:
            endpoints[scheme] = (parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    return endpoints


def non_proxy_hosts(environ: Mapping[str, str]) -> List[str]:
    """``no_proxy`` entries the JVM's pattern syntax can say (a CIDR range cannot)."""
    raw = _first(environ, "no_proxy", "NO_PROXY") or ""
    hosts = []
    for entry in (e.strip() for e in raw.split(",")):
        if not entry or "/" in entry:
            continue
        hosts.append(f"*{entry}" if entry.startswith(".") else entry)
    return hosts


def build_environment(environ: Mapping[str, str]) -> Dict[str, str]:
    """The build's environment: ``environ``, with the proxy in ``JAVA_TOOL_OPTIONS``."""
    env = dict(environ)
    existing = env.get("JAVA_TOOL_OPTIONS", "")
    endpoints = proxy_endpoints(environ)
    if not endpoints or "proxyHost" in existing:
        return env
    options = [
        f"-D{scheme}.{key}={value}"
        for scheme, (host, port) in endpoints.items()
        for key, value in (("proxyHost", host), ("proxyPort", port))
    ]
    hosts = non_proxy_hosts(environ)
    if hosts:
        options.append(f"-Dhttp.nonProxyHosts={'|'.join(hosts)}")
    env["JAVA_TOOL_OPTIONS"] = " ".join(filter(None, [existing, *options]))
    return env
