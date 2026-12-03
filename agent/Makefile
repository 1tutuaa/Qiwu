.PHONY: run test smoke eval
run:
	uv run --locked python -m uvicorn app.commerce.server:app --host 127.0.0.1 --port 8011
test:
	uv run --locked python -m pytest tests -q
smoke:
	uv run --locked python -m scripts.verify_commerce_agent
eval:
	uv run --locked python -m scripts.eval_commerce_core --project . --fixture eval/commerce-core/v1 --output eval/verification/core-$$(date +%Y%m%d-%H%M%S)
