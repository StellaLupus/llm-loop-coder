.PHONY: test install uninstall

test:
	python3 -m pytest tests -q -p no:cacheprovider

install:
	./install.sh

uninstall:
	./install.sh --uninstall
