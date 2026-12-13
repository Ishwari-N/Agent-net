install:
	python -m pip install -r requirements.txt
test:
	python -m pytest -q
demo:
	python demo.py
run:
	python -m uvicorn main:app
lint:
	python -m ruff check .
