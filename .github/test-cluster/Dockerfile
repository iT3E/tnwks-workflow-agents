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
FROM registry.k8s.io/agent-sandbox/agent-sandbox-controller:v1.0.13@sha256:28496b7eae1e878f19e66e268906da2b1d029701ef684ac3bd6514f124a3715d AS agent-sandbox-controller
