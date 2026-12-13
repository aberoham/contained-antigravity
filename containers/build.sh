#!/usr/bin/env bash
# Build the image the plugin runs agy in, for the current user's ids: a base
# image without agy, then the agy layer on top. Then delete the untagged
# images earlier builds of this project left behind.
# Rebuilding does not touch the container sign-in, so after the image is
# deleted (a `docker system prune`, a new Colima disk) this is all that is
# needed.
#
# Environment: AGY_IMAGE (default agy-sandbox:experiment).
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
image="${AGY_IMAGE:-agy-sandbox:experiment}"
# shellcheck source=containers/docker-up.sh
source "${here}/docker-up.sh"

# The TLS interception roots are git-ignored; take them from Docker's own
# certificate directory when this checkout has none.
shopt -s nullglob
local_certs=("${here}"/certs/*.crt)
docker_certs=("${HOME}"/.docker/certs.d/*.crt)
if ((${#local_certs[@]} == 0 && ${#docker_certs[@]} > 0)); then
    echo "Copying ${#docker_certs[@]} interception root(s) from ~/.docker/certs.d."
    cp "${docker_certs[@]}" "${here}/certs/"
fi

# The base (everything except agy) is tagged beside the image, and the agy
# layer is added by the plugin's own code, which container jobs also use to
# update agy without rebuilding the base.
export AGY_IMAGE="${image}"
scripts="${here}/../plugins/agy/scripts"
base="$(PYTHONPATH="${scripts}" python3 -c 'from agylib.container import base_image_name; print(base_image_name())')"
docker build --build-arg "UID=$(id -u)" --build-arg "GID=$(id -g)" -t "${base}" "${here}"
PYTHONPATH="${scripts}" python3 -c 'import sys; from agylib.container import build_cli; sys.exit(build_cli())'
# Each rebuild leaves the previous image untagged. The label limits the prune
# to this project's images. Images built before the project was renamed carry
# the agy-cc.image label, so the first build after the rename removes those too.
# A prune can fail when another runs at the same time (such as the test
# suite's), which must not turn a successful build into a failure.
for label in contained-antigravity.image=sandbox agy-cc.image=sandbox; do
    docker image prune --force --filter "label=${label}" >/dev/null ||
        echo "Could not remove old ${label} images; run: docker image prune --filter label=${label}" >&2
done
echo "Built ${image} for user $(id -u):$(id -g)."
