"""
발화 관련 헬퍼 함수
dedupe_key 생성 등 공용 함수
"""
from typing import Optional
from datetime import datetime


def generate_dedupe_key(
    trigger_type: str,
    category: str,
    identifier: str,
    date: Optional[str] = None
) -> str:
    """
    dedupe_key 생성 (공용 헬퍼 함수)
    
    Args:
        trigger_type: 트리거 타입 (event / followup / system)
        category: 카테고리 (calendar / greeting / decision 등)
        identifier: 고유 식별자 (event_id, topic 등)
        date: 날짜 (YYYY-MM-DD 형식, 선택적)
    
    Returns:
        dedupe_key 문자열
    
    Examples:
        - followup:decision:memory_backend
        - event:calendar:meeting_2024_10_04_0900
        - event:greeting:2024-10-04:morning
    """
    parts = [trigger_type, category]
    
    if date:
        parts.append(date)
    
    parts.append(identifier)
    
    return ":".join(parts)


def generate_calendar_dedupe_key(event_id: str) -> str:
    """캘린더 이벤트용 dedupe_key 생성"""
    return generate_dedupe_key("event", "calendar", event_id)


def generate_greeting_dedupe_key(time_slot: str) -> str:
    """인사용 dedupe_key 생성 (날짜 포함)"""
    today = datetime.now().strftime("%Y-%m-%d")
    return generate_dedupe_key("event", "greeting", time_slot, date=today)


def generate_followup_dedupe_key(category: str, topic: str) -> str:
    """후속 질문용 dedupe_key 생성"""
    return generate_dedupe_key("followup", category, topic)


