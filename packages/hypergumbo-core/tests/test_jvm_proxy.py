# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/jvm_proxy.py
"""The user's proxy variables, translated into what a JVM reads.

Pure functions of the environment mapping they are given: nothing here starts a
JVM or reads this machine's own proxy variables.
"""
from __future__ import annotations

from hypergumbo_core.jvm_proxy import build_environment, proxy_endpoints

PROXY = {"https_proxy": "http://10.0.0.1:3128", "no_proxy": "localhost,.internal,10.0.0.0/8"}


def test_the_endpoints_read_either_spelling_and_default_the_port() -> None:
    assert proxy_endpoints({}) == {}
    assert proxy_endpoints({"HTTPS_PROXY": "proxy.example:8080", "http_proxy": "https://p.example"}) == {
        "https": ("proxy.example", 8080), "http": ("p.example", 443)}
    assert proxy_endpoints({"http_proxy": "http://p.example"}) == {"http": ("p.example", 80)}
    assert proxy_endpoints({"https_proxy": "http://:3128"}) == {}


def test_the_jvm_gets_the_proxy_as_system_properties() -> None:
    env = build_environment({**PROXY, "JAVA_TOOL_OPTIONS": "-Djavax.net.ssl.trustStore=/t", "X": "y"})
    assert env["X"] == "y"
    assert env["JAVA_TOOL_OPTIONS"] == (
        "-Djavax.net.ssl.trustStore=/t -Dhttps.proxyHost=10.0.0.1 -Dhttps.proxyPort=3128 "
        "-Dhttp.nonProxyHosts=localhost|*.internal")


def test_a_proxy_the_user_already_gave_the_jvm_is_left_alone() -> None:
    given = {**PROXY, "JAVA_TOOL_OPTIONS": "-Dhttps.proxyHost=other"}
    assert build_environment(given) == given
    assert build_environment({"PATH": "/bin"}) == {"PATH": "/bin"}


def test_without_no_proxy_there_is_no_exclusion_list() -> None:
    env = build_environment({"https_proxy": "http://p:1"})
    assert env["JAVA_TOOL_OPTIONS"] == "-Dhttps.proxyHost=p -Dhttps.proxyPort=1"
