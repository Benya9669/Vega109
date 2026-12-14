.PHONY: test check install update

test:
	python3 -m pytest

check:
	python3 -m compileall -q backend
	node --check frontend/app.js

install:
	sudo ./install.sh

update:
	sudo ./install.sh
