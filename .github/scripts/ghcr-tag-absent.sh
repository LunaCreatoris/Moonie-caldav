#!/usr/bin/env bash
# Exit 0 when IMAGE:TAG is not in GitHub's container registry, 1 when it is already there, 2 when the registry
# cannot tell (any other answer): a published version is never pushed again. Prints no credential, and hands the
# credentials to curl on its standard input (a config read with -K -), never on its command line, which every
# process of the runner can read.
#
#   GITHUB_ACTOR=<user> GITHUB_TOKEN=<token> ghcr-tag-absent.sh ghcr.io/<owner>/<name> <tag>
set -euo pipefail

image=${1:?usage: ghcr-tag-absent.sh ghcr.io/<owner>/<name> <tag>}
tag=${2:?usage: ghcr-tag-absent.sh ghcr.io/<owner>/<name> <tag>}
repository=${image#ghcr.io/}
token=$(printf 'user = "%s:%s"\n' "${GITHUB_ACTOR:?}" "${GITHUB_TOKEN:?}" \
  | curl -fsS -K - "https://ghcr.io/token?scope=repository:${repository}:pull" | jq -r .token)
accept="application/vnd.oci.image.index.v1+json,application/vnd.oci.image.manifest.v1+json"
accept="$accept,application/vnd.docker.distribution.manifest.list.v2+json,application/vnd.docker.distribution.manifest.v2+json"
status=$(printf 'header = "Authorization: Bearer %s"\n' "$token" \
  | curl -sS -K - -o /dev/null -w '%{http_code}' -H "Accept: ${accept}" "https://ghcr.io/v2/${repository}/manifests/${tag}")
case $status in
  404) echo "${image}:${tag} is not published yet" ;;
  200) echo "${image}:${tag} is already published: a version is never pushed twice" >&2; exit 1 ;;
  *) echo "the registry answered ${status} for ${image}:${tag}: cannot tell whether it is published" >&2; exit 2 ;;
esac
