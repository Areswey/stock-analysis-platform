.PHONY: setup init bootstrap update run schedule test check

setup:
	python3 -m pip install -e .

init:
	PYTHONPATH=src python3 -m stockdata.cli initdb

bootstrap:
	PYTHONPATH=src python3 -m stockdata.cli bootstrap

update:
	PYTHONPATH=src python3 -m stockdata.cli update

run:
	PYTHONPATH=src python3 -m stockdata.cli serve

schedule:
	PYTHONPATH=src python3 -m stockdata.cli schedule

test:
	PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -B -m unittest discover -s tests

check:
	PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -B scripts/deep_check.py
