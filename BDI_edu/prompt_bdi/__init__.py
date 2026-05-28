"""프롬프트 기반 BDI 오케스트레이터 (한국사 튜터).

RAG-BDI 흐름도(Listen→Input_Refiner→Intention_Classifier→QA/Desire/Task→Output_Refiner)를
파이썬 함수가 아니라 'LLM 프롬프트 + JSON 계약'으로 구현한다. 지식은 단원별 프롬프트
파일(knowledge/unit_<id>.md)을 컨텍스트에 주입해 공급한다.
"""

from .orchestrator import PromptBDIOrchestrator

__all__ = ["PromptBDIOrchestrator"]
