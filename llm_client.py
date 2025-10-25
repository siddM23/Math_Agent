"""Flexible OpenAI client supporting role-based configs and structured output."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Type

from openai import OpenAI
from pydantic import BaseModel


@dataclass
class GenerationConfig:
    """Configuration parameters for a single LLM generation."""

    model: str
    temperature: float = 0.1
    max_output_tokens: int = 800
    system_prompt: Optional[str] = None
    schema: Optional[Type[BaseModel]] = None


@dataclass
class LLMResult:
    """Container for generation results."""

    text: str
    parsed: Optional[BaseModel]
    raw: Any


class LLMClient:
    """Sync client that wraps OpenAI Responses API."""

    def __init__(self, api_key: Optional[str] = None):
        # OpenAI SDK reads key from env if None
        self._client = OpenAI(api_key=api_key)

    def generate(
        self,
        messages: List[Dict[str, str]],
        config: GenerationConfig,
        schema: Optional[Type[BaseModel]] = None,
    ) -> LLMResult:
        """Generate output for the supplied messages and configuration."""

        if not messages:
            raise ValueError("messages must contain at least one item")

        final_messages: List[Dict[str, str]] = []
        if config.system_prompt:
            final_messages.append(
                {"role": "system", "content": config.system_prompt.strip()}
            )
        final_messages.extend(messages)

        target_schema = schema or config.schema

        try:
            if target_schema is not None:
                response = self._client.responses.parse(
                    model=config.model,
                    input=final_messages,
                    temperature=config.temperature,
                    max_output_tokens=config.max_output_tokens,
                    text_format=target_schema,
                )
                parsed = getattr(response, "output_parsed", None)
                text = getattr(response, "output_text", None)
                if not text and parsed is not None:
                    text = parsed.model_dump_json()
            else:
                response = self._client.responses.create(
                    model=config.model,
                    input=final_messages,
                    temperature=config.temperature,
                    max_output_tokens=config.max_output_tokens,
                )
                parsed = None
                text = getattr(response, "output_text", None)
        except Exception as exc:
            raise RuntimeError(f"OpenAI request failed: {exc}") from exc

        if not text:
            raise RuntimeError("OpenAI response did not contain textual output")

        return LLMResult(text=text.strip(), parsed=parsed, raw=response)
