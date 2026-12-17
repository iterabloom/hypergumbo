# SPDX-License-Identifier: AGPL-3.0-or-later
# shellcheck shell=bash
#
# The release before a given version, found by version, not by ancestry.
#
# Release tags are made on main, on the commit that merges dev, and the
# release scripts run on dev. A tag on a merge commit of main is never an
# ancestor of dev, so `git describe` on dev answers with the last tag that
# was (v6.1.0 here), however many releases came after it. The answer here is
# the highest tag of the form vX.Y.Z below the version being released,
# compared numerically; pre-release tags (v12.0.0-rc1) and other tags are
# never answered. Tags must be present locally (`git fetch --tags`).
#
# Used by prepare-release (the CHANGELOG compare link) and bump-version (the
# warning that tracker source changed since the last release).
# (history: WI-muzos)

# previous_release_tag VERSION -> prints e.g. "v11.0.0", or nothing when no
# release tag lies below VERSION. Always returns 0.
previous_release_tag() {
    local version="$1" tag
    while IFS= read -r tag; do
        [[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || continue
        [[ "${tag#v}" == "$version" ]] && continue
        if [[ "$(printf '%s\n%s\n' "${tag#v}" "$version" | sort -V | head -1)" == "${tag#v}" ]]; then
            printf '%s\n' "$tag"
            return 0
        fi
    done < <(git tag -l 'v*' --sort=-v:refname)
    return 0
}
