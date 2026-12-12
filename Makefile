.PHONY: install uninstall check test

# Testler ve denetimler, kurulumun bağımlılıklarını içeren sanal ortamla
# çalışır; yoksa sistem python3'üne düşer (bu durumda psutil/numpy gerektiren
# testler atlanır).
PY := $(shell [ -x "$$HOME/.jarvis/venv/bin/python" ] && echo "$$HOME/.jarvis/venv/bin/python" || command -v python3)

install:
	./install.sh

uninstall:
	./uninstall.sh

check:
	$(PY) -m py_compile jarvisd/*.py jarvis.py && \
	bash -n install.sh uninstall.sh bin/jarvis jarvisd/install_privileged.sh && \
	echo OK

test:
	$(PY) -m unittest discover -s tests -v
