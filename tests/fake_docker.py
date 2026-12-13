#!/usr/bin/env python3
"""A stand-in for the docker client, driven by FAKE_DOCKER_MODE.

With FAKE_DOCKER_MODE=absent (the default) the daemon is unreachable, so the
companion falls back to host mode. With FAKE_DOCKER_MODE=present, `docker run`
runs the container's command on the host in the same process: the image's
entrypoint is the fake agy named by AGY_BIN, `--entrypoint` picks another
program, and the mounts are ignored because the plugin mounts every path at
its host path. Every invocation is appended to FAKE_DOCKER_CALLS.

`docker build` saves the Dockerfile it reads on standard input to
FAKE_DOCKER_STATE and gives the new image agy FAKE_DOCKER_BUILT_VERSION
(default 1.5.40), or fails when FAKE_DOCKER_BUILD_FAILS is set; `docker tag`
then makes the tagged name run that version, unless FAKE_DOCKER_TAG_FAILS is
set (FAKE_DOCKER_TAG_SLEEPS delays it by that many seconds). FAKE_DOCKER_NO_BASE makes the
base image (a tag ending in -base) missing, FAKE_DOCKER_BASE_INSPECT_FAILS
makes inspecting it fail for another reason, and FAKE_DOCKER_BASE_USER sets
its USER.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time

VALUE_OPTIONS = {"--entrypoint", "--name", "--user", "--env", "--volume", "--workdir", "--format"}


def record(argv: list[str]) -> None:
    calls = os.environ.get("FAKE_DOCKER_CALLS")
    if calls:
        with open(calls, "a") as handle:
            handle.write(json.dumps(argv) + "\n")


def parse_run(argv: list[str]) -> tuple[dict[str, list[str]], str, list[str]]:
    """Split `docker run` arguments into options (each with its values), the image and the command."""
    options: dict[str, list[str]] = {}
    index = 0
    while index < len(argv):
        arg = argv[index]
        if not arg.startswith("-"):
            return options, arg, argv[index + 1 :]
        if "=" in arg:
            key, value = arg.split("=", 1)
            options.setdefault(key, []).append(value)
        elif arg in VALUE_OPTIONS:
            options.setdefault(arg, []).append(argv[index + 1])
            index += 1
        else:
            options.setdefault(arg, [])
        index += 1
    raise SystemExit("fake docker: no image given")


BUILT_ID = "sha256:built"


def load_state() -> dict:
    path = os.environ.get("FAKE_DOCKER_STATE")
    if not path or not os.path.exists(path):
        return {"tags": {}}
    with open(path) as handle:
        return json.load(handle)


def save_state(state: dict) -> None:
    with open(os.environ["FAKE_DOCKER_STATE"], "w") as handle:
        json.dump(state, handle)


def image_version(image: str) -> str | None:
    if image == BUILT_ID:
        return os.environ.get("FAKE_DOCKER_BUILT_VERSION", "1.5.40")
    return load_state()["tags"].get(image)


def build(argv: list[str]) -> int:
    state = load_state()
    state.setdefault("dockerfiles", []).append(sys.stdin.read())
    save_state(state)
    if os.environ.get("FAKE_DOCKER_BUILD_FAILS"):
        sys.stderr.write("ERROR: failed to solve: process did not complete successfully: exit code: 22\n")
        return 1
    (iidfile,) = [arg.split("=", 1)[1] for arg in argv if arg.startswith("--iidfile=")]
    with open(iidfile, "w") as handle:
        handle.write(BUILT_ID)
    return 0


def tag(source: str, target: str) -> int:
    state = load_state()
    state["tags"][target] = image_version(source)
    save_state(state)
    return 0


def run(argv: list[str]) -> None:
    options, image, command = parse_run(argv)
    entrypoint = options.get("--entrypoint", ["agy"])[0]
    if entrypoint == "agy":
        program = os.environ["AGY_BIN"]
    elif entrypoint == "python3":
        program = sys.executable
    else:
        program = shutil.which(entrypoint) or entrypoint
    env = dict(os.environ, FAKE_AGY_IN_CONTAINER="1")
    version = image_version(image)
    if version:
        env["FAKE_IMAGE_VERSION"] = version
    for assignment in options.get("--env", []):
        key, value = assignment.split("=", 1)
        env[key] = value
    if options.get("--workdir"):
        os.chdir(options["--workdir"][0])
    os.execve(program, [program, *command], env)


def main() -> int:
    argv = sys.argv[1:]
    record(argv)
    mode = os.environ.get("FAKE_DOCKER_MODE", "absent")
    if mode == "absent":
        sys.stderr.write("Cannot connect to the Docker daemon\n")
        return 1
    if argv[:1] == ["info"]:
        print("29.0.0")
        return 0
    if argv[:2] == ["image", "inspect"]:
        if argv[-1].endswith("-base"):
            if os.environ.get("FAKE_DOCKER_NO_BASE"):
                sys.stderr.write(f"Error response from daemon: No such image: {argv[-1]}\n")
                return 1
            if os.environ.get("FAKE_DOCKER_BASE_INSPECT_FAILS"):
                sys.stderr.write("error during connect: context deadline exceeded\n")
                return 1
            if "{{.Config.User}}" in argv and os.environ.get("FAKE_DOCKER_BASE_USER"):
                print(os.environ["FAKE_DOCKER_BASE_USER"])
                return 0
        if "{{.Config.User}}" in argv:
            print(os.environ.get("FAKE_DOCKER_IMAGE_USER", f"{os.getuid()}:{os.getgid()}"))
        else:
            print("sha256:fake")
        return 0
    # FAKE_DOCKER_RM_FAILS names containers (by substring, or "1" for all)
    # that survive `rm --force`, as one can when the daemon is in trouble.
    stuck = os.environ.get("FAKE_DOCKER_RM_FAILS", "")
    survives = bool(stuck) and (stuck == "1" or stuck in " ".join(argv))
    if argv[:1] == ["rm"]:
        if survives:
            sys.stderr.write("Error response from daemon: could not kill container\n")
            return 1
        return 0
    if argv[:1] == ["ps"]:
        if survives:
            print("0123456789ab")
        return 0
    if argv[:1] == ["build"]:
        return build(argv[1:])
    if argv[:1] == ["tag"]:
        if os.environ.get("FAKE_DOCKER_TAG_SLEEPS"):
            time.sleep(float(os.environ["FAKE_DOCKER_TAG_SLEEPS"]))
        if os.environ.get("FAKE_DOCKER_TAG_FAILS"):
            sys.stderr.write("Error response from daemon: no such image\n")
            return 1
        return tag(argv[1], argv[2])
    if argv[:2] in (["image", "rm"], ["image", "prune"], ["builder", "prune"]):
        return 0
    if argv[:1] == ["run"]:
        if "_export" in argv and os.environ.get("FAKE_DOCKER_EXPORT_SLEEPS"):
            time.sleep(60)
        if "_export" in argv and os.environ.get("FAKE_DOCKER_EXPORT_FAILS"):
            sys.stderr.write("export: no space left on device\n")
            return 1
        run(argv[1:])
    sys.stderr.write(f"fake docker: unsupported command {argv}\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
