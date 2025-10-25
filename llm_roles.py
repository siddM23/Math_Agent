"""Role-specific schemas and default configs for LLM calls."""

from __future__ import annotations

from dataclasses import replace
from typing import Dict, List, Optional, Type

from pydantic import BaseModel, Field

from llm_client import GenerationConfig


class DecompositionStepModel(BaseModel):
    step: int
    description: str


class DecompositionResponseModel(BaseModel):
    question: str
    is_atomic: bool
    decomposition: List[DecompositionStepModel] = Field(default_factory=list)


class AtomicSolveResponseModel(BaseModel):
    task: str
    answer: str
    explanation: str


class CombineResponseModel(BaseModel):
    task: str
    answer: str
    explanation: str


ROLE_SCHEMAS: Dict[str, Type[BaseModel]] = {
    "decompose": DecompositionResponseModel,
    "solve_atomic": AtomicSolveResponseModel,
    "combine": CombineResponseModel,
}

ROLE_CONFIGS: Dict[str, GenerationConfig] = {
    role: GenerationConfig(model="gpt-4o-mini", schema=schema)
    for role, schema in ROLE_SCHEMAS.items()
}


def resolve_role_config(role: str, model_name: Optional[str] = None) -> GenerationConfig:
    """Return a GenerationConfig for the given role and optional override model."""
    base = ROLE_CONFIGS.get(role, GenerationConfig(model="gpt-4o-mini"))
    if model_name:
        return replace(base, model=model_name)
    return base
