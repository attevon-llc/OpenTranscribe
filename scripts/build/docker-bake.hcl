# The build definitions of every published OpenTranscribe image: Dockerfile, context, target,
# platforms and capability per component (plan 11, CTR-4 step 3; CTR-1 chose Bake).
#
# Read by scripts/lib/component-platforms.sh (so by `docker-build-push.sh list-platforms` and
# `engine-image-build.sh`) through `docker buildx bake -f scripts/build/docker-bake.hcl --print`,
# which evaluates this file and needs no daemon, so the component table has one home. The matrix
# also defines an implicit group named `engines` that lists its legs in matrix order. Leg tags, index assembly, signing and
# scans stay in shell (scripts/lib/component-builds.sh, scripts/lib/docker-build-push/).
#
# Docs: https://docs.docker.com/build/bake/reference/ (target, inherits, matrix, labels),
# https://docs.docker.com/build/bake/matrices/ (a matrix of maps; every generated target needs a
# unique `name`), https://docs.docker.com/build/bake/inheritance/.
#
# Paths are relative to the repository root: run bake from there (the build script does).

# Capability is restated in a label so `--print` carries it: cuda, cpu, or multiarch for the
# images that have no GPU or CPU variant (frontend, docs; issue #680).
target "_capability_cuda" {
  labels = { "org.opentranscribe.capability" = "cuda" }
}

target "_capability_cpu" {
  labels = { "org.opentranscribe.capability" = "cpu" }
}

target "_capability_multiarch" {
  labels = { "org.opentranscribe.capability" = "multiarch" }
}

group "default" {
  targets = ["backend", "lite", "frontend", "docs", "engines"]
}

# The backend: one Dockerfile, two targets (backend/Dockerfile.prod).
target "backend" {
  inherits   = ["_capability_cuda"]
  context    = "backend"
  dockerfile = "Dockerfile.prod"
  target     = "cuda"
  platforms  = ["linux/amd64"]
}

target "lite" {
  inherits  = ["backend", "_capability_cpu"]
  target    = "lite"
  args      = { REQUIREMENTS = "requirements-lite.txt" }
  platforms = ["linux/amd64", "linux/arm64"]
}

target "frontend" {
  inherits   = ["_capability_multiarch"]
  context    = "frontend"
  dockerfile = "Dockerfile.prod"
  platforms  = ["linux/amd64", "linux/arm64"]
}

target "docs" {
  inherits   = ["_capability_multiarch"]
  context    = "docs-site"
  dockerfile = "Dockerfile.prod"
  args       = { DOCS_BASE_URL = "/docs/" }
  platforms  = ["linux/amd64", "linux/arm64"]
}

# The six engine images: one Dockerfile (context: the repository root), a cargo feature list and
# a Dockerfile stage per leg. `engine` is the sm_80-tier CUDA image (speakrs `cuda-rtx30`, which
# also runs Ada); `engine-lite` is the CPU image for lite mode and arm64 hosts; the four
# per-family images select speakrs' PTX tier for that family. Each is its own repository,
# `opentranscribe-<name>`, because one repository's index cannot span two images of one platform.
# The block is `engines`, not `engine`: a matrix block also defines a group of its own name, and
# `bake engine` must build the one leg named engine, not the group of all six.
target "engines" {
  name       = leg.name
  matrix     = {
    leg = [
      { name = "engine", features = "cuda-rtx30,cpu", stage = "runtime", capability = "cuda", platforms = ["linux/amd64"] },
      { name = "engine-lite", features = "cpu", stage = "runtime-cpu", capability = "cpu", platforms = ["linux/amd64", "linux/arm64"] },
      { name = "engine-rtx40", features = "cuda-rtx40,cpu", stage = "runtime", capability = "cuda", platforms = ["linux/amd64"] },
      { name = "engine-rtx50", features = "cuda-rtx50,cpu", stage = "runtime", capability = "cuda", platforms = ["linux/amd64"] },
      { name = "engine-sm90", features = "cuda-sm90,cpu", stage = "runtime", capability = "cuda", platforms = ["linux/amd64"] },
      { name = "engine-sm75", features = "cuda-rtx20,cpu", stage = "runtime", capability = "cuda", platforms = ["linux/amd64"] },
    ]
  }
  context    = "."
  dockerfile = "engine/Dockerfile.prod"
  target     = leg.stage
  args       = { ENGINE_FEATURES = leg.features }
  labels     = { "org.opentranscribe.capability" = leg.capability }
  platforms  = leg.platforms
}
