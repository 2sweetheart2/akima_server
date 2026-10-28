
import logging

from langchain_core.callbacks import BaseCallbackHandler

logger = logging.getLogger(__name__)


class TokenUsageCallback(BaseCallbackHandler):
    def __init__(self):
        self.input_tokens = 0
        self.output_tokens = 0
        self.total_tokens = 0
        self.cost = 0.0
        self.has_cost = False
        self.models = set()

    def on_llm_end(self, response, **kwargs):
        for generations in response.generations:
            for generation in generations:
                msg = getattr(generation, "message", None)
                if msg is None:
                    continue

                usage = getattr(msg, "usage_metadata", None) or {}
                metadata = getattr(msg, "response_metadata", {}) or {}
                provider_usage = metadata.get("token_usage") or {}

                input_tokens = usage.get(
                    "input_tokens",
                    provider_usage.get("prompt_tokens"),
                )
                output_tokens = usage.get(
                    "output_tokens",
                    provider_usage.get("completion_tokens"),
                )
                total_tokens = usage.get(
                    "total_tokens",
                    provider_usage.get("total_tokens"),
                )

                cost = provider_usage.get("cost")
                if cost is None:
                    cost = metadata.get("cost")

                if (
                    input_tokens is None
                    and output_tokens is None
                    and total_tokens is None
                    and cost is None
                ):
                    continue

                input_tokens = int(input_tokens or 0)
                output_tokens = int(output_tokens or 0)

                self.input_tokens += input_tokens
                self.output_tokens += output_tokens
                self.total_tokens += int(
                    total_tokens
                    if total_tokens is not None
                    else input_tokens + output_tokens
                )

                if cost is not None:
                    self.cost += float(cost)
                    self.has_cost = True

                model_name = metadata.get("model_name")
                if model_name:
                    self.models.add(model_name)

    def log_summary(self):
        model = ", ".join(sorted(self.models)) or "unknown"
        cost = f"${self.cost:.6f}" if self.has_cost else "n/a"

        logger.info(
            "LLM | %s | in: %s | out: %s | total: %s | cost: %s",
            model,
            f"{self.input_tokens:,}",
            f"{self.output_tokens:,}",
            f"{self.total_tokens:,}",
            cost,
        )

