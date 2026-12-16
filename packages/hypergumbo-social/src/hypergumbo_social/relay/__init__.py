# SPDX-License-Identifier: AGPL-3.0-or-later
"""The relay program anyone can run (``hypergumbo-social-relay``).

A relay is untrusted plumbing: it cannot read anything private (there is
nothing private in an envelope) and cannot forge one (envelopes are signed). It
accepts envelopes over HTTP behind a Tor onion service, keeps them in a git
repository, and pushes that repository to its operator's clearnet mirror, where
readers fetch it. No relay is special and nothing in this program names an
operator: each operator supplies their own onion service, repository and
mirror remote. See :mod:`hypergumbo_social.relay.server`.
"""
