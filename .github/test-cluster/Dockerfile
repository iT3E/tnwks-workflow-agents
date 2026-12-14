# The images of the test cluster of CI, each at a tag and its digest, with the
# pins of the agent image repository. Nothing builds this file. It is here so
# that Renovate sees each image and moves its tag and digest. tests/kind/up.sh
# reads the references by stage name.
#
# The OpenShell release (chart and sandbox runtime) is not here: it is the
# stage `openshell-release` of the Dockerfile of the image.

# The node of the kind cluster: the Kubernetes release of the test.
FROM kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5 AS kind-node

# The controller of Agent Sandbox. The test applies the release manifest of
# this version, with the image pinned to this digest.
FROM registry.k8s.io/agent-sandbox/agent-sandbox-controller:v1.0.14@sha256:31d7b52e203f7ee833e7d0050e2ba3a97be88c980387f7128c831798eb0a38d3 AS agent-sandbox-controller
