# network-automation-lab
# Typical flow: make install images up configure test down
SHELL := /bin/bash
PYTHON ?= python3
SUDO ?= $(shell [ "$$(id -u)" = 0 ] || echo sudo)
TOPO := generated/lab.clab.yml
BATFISH_IMAGE ?= batfish/allinone@sha256:54cb0ed94fd9a3c1ca0985f73e5be479e955cee9b9f6a6799b66be3364fd8e5c

.PHONY: help install images validate render render-check check-configs up configure check backup \
        test test-unit test-policy batfish-up batfish-test batfish-down promtool lint down clean

help:  ## list targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-14s %s\n", $$1, $$2}'

install:  ## install Python dependencies
	$(PYTHON) -m pip install -r requirements-dev.txt

images:  ## build the FRR and host container images
	docker build -t nal-frr:local images/frr
	docker build -t nal-host:local images/host

validate:  ## schema + semantic checks of sot/network.yaml
	$(PYTHON) -m netlab validate

render: validate  ## regenerate generated/ from the source of truth
	$(PYTHON) -m netlab render

render-check:  ## fail if generated/ is out of date
	$(PYTHON) -m netlab render --check

check-configs:  ## parse every generated config with vtysh, nft, dnsmasq, chronyd, promtool
	./scripts/check-configs.sh

up: render  ## deploy the topology with containerlab (FRR starts with no routing config)
	$(SUDO) modprobe -a 8021q bridge wireguard 2>/dev/null || true
	$(SUDO) containerlab deploy -t $(TOPO) --reconfigure

configure:  ## push generated config to the running lab (idempotent)
	$(PYTHON) -m netlab deploy

check:  ## dry run: show what configure would change; exit 2 if anything differs
	$(PYTHON) -m netlab deploy --check

backup:  ## save running state to backups/
	$(PYTHON) -m netlab backup

test:  ## live tests against the running lab
	$(PYTHON) -m pytest tests/live -v

test-unit:  ## unit tests (no lab, no containers)
	$(PYTHON) -m pytest tests/unit -q

test-policy:  ## offline firewall policy tests (needs root or passwordless sudo for a netns)
	$(PYTHON) -m pytest tests/policy -q

batfish-up:  ## start the Batfish service
	docker run -d --name batfish -p 9996:9996 $(BATFISH_IMAGE)

batfish-test:  ## Batfish analysis of the generated configs
	BATFISH_REQUIRED=1 $(PYTHON) -m pytest tests/batfish -v

batfish-down:
	docker rm -f batfish

promtool:  ## unit-test the Prometheus alert rules (uses promtool from the host image)
	docker run --rm -v $$PWD/monitoring:/m:ro -w /m/tests nal-host:local promtool test rules network.test.yml

lint:  ## yamllint, ruff, schema, render drift
	yamllint .
	ruff check .
	ruff format --check .
	$(PYTHON) -m netlab validate
	$(PYTHON) -m netlab render --check

down:  ## destroy the lab
	$(SUDO) containerlab destroy -t $(TOPO) --cleanup

clean:
	rm -rf build backups/*/ generated/clab-*
