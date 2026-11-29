"""材料问答公共数据结构：Citation 与 Answer。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class Citation:
    chunk_id: str
    material_id: int
    filename: str
    page: int
    snippet: str
    bm25: float
    vec: float


@dataclass
class Answer:
    question: str
    refused: bool
    answer: str
    route: str
    reason: str = ""
    citations: list[Citation] = field(default_factory=list)
    diagnostics: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)
