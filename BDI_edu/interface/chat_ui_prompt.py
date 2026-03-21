# 최종수정 2025-10-06, 21:13

# --- Python 3.10+ 호환성 패치 ---
import collections, collections.abc
for name in ["Hashable","Iterable","Iterator","Mapping","MutableMapping"]:
    if not hasattr(collections, name):
        setattr(collections, name, getattr(collections.abc, name))

# FastAPI
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, validator
import logging
import os
import re
from typing import Dict, Any, Optional, List

# 내부 로직 import
from .bdi_flow_components import BDIFlowOrchestrator
from belief.state_manager import StateManager

# 로깅 설정
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# 전역 상태 관리
user_sessions: Dict[str, StateManager] = {}
conversation_history: Dict[str, List[Dict[str, str]]] = {}

# FastAPI 앱 객체
app = FastAPI(title="BDI Tutor Chat", version="1.0.0")

# ==== 헬퍼 함수 ====
def get_user_state(user_id: str = "default") -> StateManager:
    """사용자별 상태 관리자 반환"""
    if user_id not in user_sessions:
        user_sessions[user_id] = StateManager()
        conversation_history[user_id] = []
        logger.info(f"새 사용자 세션 생성: {user_id}")
    return user_sessions[user_id]

def get_conversation_context(user_id: str, max_history: int = 3) -> str:
    """사용자의 대화 이력을 컨텍스트로 반환"""
    if user_id not in conversation_history:
        return ""
    
    history = conversation_history[user_id][-max_history:]
    context_parts = []
    
    for entry in history:
        if entry.get("question"):
            context_parts.append(f"이전 질문: {entry['question']}")
        if entry.get("answer"):
            context_parts.append(f"이전 답변: {entry['answer'][:100]}...")
    
    return "\n".join(context_parts) if context_parts else ""

def add_to_conversation_history(user_id: str, question: str, answer: str):
    """대화 이력에 추가"""
    if user_id not in conversation_history:
        conversation_history[user_id] = []
    
    conversation_history[user_id].append({
        "question": question,
        "answer": answer,
        "timestamp": "2024-01-01T00:00:00Z"  # 실제로는 datetime.now().isoformat()
    })
    
    # 최대 10개까지만 유지
    if len(conversation_history[user_id]) > 10:
        conversation_history[user_id] = conversation_history[user_id][-10:]

def _substitute_atom(atom, bindings):
    """Atom의 변수를 바인딩 값으로 대체"""
    new_args = []
    for arg in atom.arguments:
        if hasattr(arg, 'name'):  # Variable인 경우
            var_name = arg.name
            if var_name in bindings:
                new_args.append(bindings[var_name])
            else:
                new_args.append(arg)
        else:
            new_args.append(arg)
    
    # 새로운 Atom 객체 생성
    return type('Atom', (), {
        'predicate': atom.predicate,
        'arguments': new_args
    })()

def analyze_question_type(question: str) -> str:
    """질문 유형 분석"""
    question_lower = question.lower()
    if any(word in question_lower for word in ["언제", "몇 년", "년도"]):
        return "temporal"
    elif any(word in question_lower for word in ["누구", "누가", "인물"]):
        return "person"
    elif any(word in question_lower for word in ["왜", "원인", "이유"]):
        return "causal"
    elif any(word in question_lower for word in ["어떻게", "방법", "과정"]):
        return "process"
    else:
        return "general"

def is_korean_history_related(question: str) -> bool:
    """교육과정 데이터와 관련된 질문인지 확인"""
    question_lower = question.lower()
    
    # 인사말이나 일반 대화 키워드
    greeting_keywords = [
        "안녕", "안녕하세요", "안녕히", "하이", "hello", "hi",
        "고마워", "감사", "고마워요", "감사합니다",
        "잘가", "잘가요", "안녕히가세요", "bye", "goodbye"
    ]
    
    # 인사말인 경우 False
    if any(greeting in question_lower for greeting in greeting_keywords):
        return False
    
    # 교육과정 데이터가 없으면 False
    if not prompt_data:
        return False
    
    # 교육과정 데이터의 키워드 추출 및 매칭
    education_keywords = []
    for data_item in prompt_data:
        # 간단한 키워드 추출 (실제로는 더 정교한 파싱 필요)
        if '"topic"' in data_item:
            # topic 추출
            topic_match = re.search(r'"topic":\s*"([^"]+)"', data_item)
            if topic_match:
                education_keywords.append(topic_match.group(1).lower())
        
        if '"subtopic"' in data_item:
            # subtopic 추출
            subtopic_match = re.search(r'"subtopic":\s*"([^"]+)"', data_item)
            if subtopic_match:
                education_keywords.append(subtopic_match.group(1).lower())
        
        if '"period"' in data_item:
            # period 추출
            period_match = re.search(r'"period":\s*"([^"]+)"', data_item)
            if period_match:
                education_keywords.append(period_match.group(1).lower())
        
        if '"tags"' in data_item:
            # tags 추출
            tags_match = re.search(r'"tags":\s*\[([^\]]+)\]', data_item)
            if tags_match:
                tags_str = tags_match.group(1)
                tags = [tag.strip().strip('"') for tag in tags_str.split(',')]
                education_keywords.extend([tag.lower() for tag in tags])
        
        # text 내용에서도 키워드 추출
        if '"text"' in data_item:
            text_match = re.search(r'"text":\s*"([^"]+)"', data_item)
            if text_match:
                text_content = text_match.group(1).lower()
                # 중요한 키워드들 추출
                important_keywords = ["19세기", "20세기", "제국주의", "열강", "흥선대원군", "조선", "강화도", "병인양요", "신미양요"]
                for keyword in important_keywords:
                    if keyword in text_content:
                        education_keywords.append(keyword)
    
    # 사용자 질문이 교육과정 키워드와 매칭되는지 확인
    for keyword in education_keywords:
        if keyword in question_lower:
            logger.info(f"교육과정 키워드 매칭: {keyword}")
            return True
    
    # 퀴즈 요청 키워드도 확인
    quiz_keywords = ["퀴즈", "문제", "내줘", "만들어", "생성", "해줘"]
    if any(keyword in question_lower for keyword in quiz_keywords):
        # 퀴즈 요청이지만 교육과정과 관련이 있는지 추가 확인
        return True
    
    return False

# ==== BDI 플로우 오케스트레이터 ====
# 프롬프트 기반 서비스에서는 BDI 오케스트레이터 사용하지 않음
# bdi_orchestrator = BDIFlowOrchestrator()

# ==== 프롬프트 기반 시스템 ====
prompt_content = None
prompt_data = []  # chat_ui_prompt.txt의 실제 데이터

def initialize_prompt_system():
    """프롬프트 기반 시스템 초기화"""
    global prompt_content, prompt_data
    try:
        # chat_ui_prompt.txt 파일 로드
        prompt_file_path = "interface/chat_ui_prompt.txt"
        if os.path.exists(prompt_file_path):
            with open(prompt_file_path, 'r', encoding='utf-8') as f:
                content = f.read()
                # prompt({...}) 형태의 데이터 파싱
                pattern = r'prompt\(\{([^}]+)\}\)'
                matches = re.findall(pattern, content, re.DOTALL)
                
                for match in matches:
                    try:
                        # 간단한 JSON 파싱 (실제로는 더 정교한 파싱 필요)
                        if '"text"' in match and '"topic"' in match:
                            prompt_data.append(match)
                    except:
                        continue
                        
            logger.info(f"✅ 프롬프트 데이터 로드 완료: {len(prompt_data)}개 항목")
        else:
            logger.warning("chat_ui_prompt.txt 파일을 찾을 수 없습니다.")
        
        # 시스템 프롬프트 설정
        prompt_content = """당신은 한국사 교육 전문가입니다. 주어진 주제에 대해 고등학교 수준의 객관식 퀴즈를 생성해주세요.

퀴즈 생성 규칙:
1. 문제는 명확하고 구체적으로 작성
2. 5개의 선택지를 제공 (정답 1개 + 오답 4개)
3. 오답은 그럴듯하지만 틀린 내용으로 구성
4. 정답은 정확한 역사적 사실에 기반
5. 한국어로 작성
6. 이미 나온 문제와 중복되지 않도록 새로운 관점이나 다른 세부사항으로 문제를 만들어주세요
7. 같은 주제라도 다른 측면(시기, 인물, 사건의 다른 부분 등)을 다루어 다양성을 확보해주세요

답변 형식 (반드시 이 형식을 따라주세요):
문제: [문제 내용]
① [선택지 1]
② [선택지 2]  
③ [선택지 3]
④ [선택지 4]
⑤ [선택지 5]

정답: [정답 번호]번 - [정답 내용]

중요: 반드시 객관식 형태로 답변해주세요. 주관식이나 서술형이 아닌 5개의 선택지가 있는 객관식 문제만 생성해주세요.

이제 주어진 주제에 대해 객관식 퀴즈를 생성해주세요."""
        
        logger.info("✅ 프롬프트 시스템 초기화 완료")
        return True
        
    except Exception as e:
        logger.error(f"프롬프트 시스템 초기화 실패: {str(e)}")
        return False

# 프롬프트 시스템 초기화
initialize_prompt_system()

def run_bdi_pipeline(question: str, user_id: str = "default") -> Dict[str, Any]:
    """BDI 플로우차트 기반 파이프라인 실행 (프롬프트 기반)"""
    try:
        logger.info(f"사용자 {user_id} 입력: {question}")
        
        # 입력 검증
        if not question or len(question.strip()) < 2:
            return {"error": "질문이 너무 짧습니다. 2글자 이상 입력해주세요."}
        
        if len(question) > 1000:
            return {"error": "질문이 너무 깁니다. 1000글자 이하로 입력해주세요."}
        
        # 프롬프트 기반 서비스에서는 LLM 기반 의도 분류 수행
        from .bdi_flow_components import IntentionClassifier
        intention_classifier = IntentionClassifier()
        intention = intention_classifier.classify(question)
        
        result = {
            "intention": intention,
            "refined_input": question,
            "success": True
        }
        
        # 교육과정 관련 질문인지 확인
        is_korean_history_question = is_korean_history_related(question)
        
        # result 객체 생성 및 타입 설정 (조건 밖에서)
        if "result" not in result:
            result["result"] = {}
        
        # 퀴즈 요청인지 확인
        quiz_keywords = ["퀴즈", "문제", "내줘", "만들어", "생성", "해줘"]
        is_quiz_request = any(keyword in question.lower() for keyword in quiz_keywords)
        
        # result 객체 타입 설정 (조건 밖에서)
        if is_quiz_request:
            result["result"]["type"] = "quiz"
        else:
            result["result"]["type"] = "answer"
        
        logger.info(f"result 객체 타입 설정 완료: {result['result']['type']}")
        
        # 교육과정과 관련된 질문인 경우 프롬프트 기반 답변 생성
        if is_korean_history_question and prompt_content:
            try:
                if is_quiz_request:
                    # 퀴즈 요청인 경우: chat_ui.py의 QuizGenerator와 동일한 방식 사용
                    system_prompt = """당신은 한국사 교육 전문가입니다. 주어진 주제에 대해 고등학교 수준의 객관식 퀴즈를 생성해주세요.

퀴즈 생성 규칙:
1. 문제는 명확하고 구체적으로 작성
2. 5개의 선택지를 제공 (정답 1개 + 오답 4개)
3. 오답은 그럴듯하지만 틀린 내용으로 구성
4. 정답은 정확한 역사적 사실에 기반
5. 한국어로 작성
6. 이미 나온 문제와 중복되지 않도록 새로운 관점이나 다른 세부사항으로 문제를 만들어주세요
7. 같은 주제라도 다른 측면(시기, 인물, 사건의 다른 부분 등)을 다루어 다양성을 확보해주세요

출력 형식:
문제: [질문 내용]
① [선택지 1]
② [선택지 2]  
③ [선택지 3]
④ [선택지 4]
⑤ [선택지 5]
정답: [정답 번호] - [정답 설명]"""
                    
                    # 히스토리 정보 추출 (chat_ui.py와 동일)
                    history_info = ""
                    topic = question
                    if "이미 나온 문제들:" in question:
                        history_info = f"\n\n중요: 다음 문제들은 이미 출제되었으므로 중복되지 않도록 다른 관점으로 문제를 만들어주세요:\n{question.split('이미 나온 문제들:')[1].split(')')[0]}"
                        topic = question.split(' (이미 나온 문제들:')[0]  # 히스토리 정보 제거
                    
                    # 관련 정보 수집
                    context_info = generate_prompt_based_answer("", topic)
                    
                    user_prompt = f"""주제: {topic}

관련 정보:
{context_info}{history_info}

위 정보를 바탕으로 객관식 퀴즈를 생성해주세요."""
                    
                    combined_prompt = f"{system_prompt}\n\n{user_prompt}"
                else:
                    # 일반 질문인 경우: 교육적 설명 프롬프트 사용
                    educational_prompt = """당신은 한국사 교육 전문가입니다. 주어진 주제에 대해 교육적이고 이해하기 쉬운 설명을 제공해주세요.

답변 규칙:
1. 정확한 역사적 사실에 기반한 설명
2. 교육적이고 이해하기 쉬운 언어 사용
3. 관련 배경과 맥락 설명
4. 학습에 도움이 되는 추가 정보 제공
5. 한국어로 작성
6. 가독성을 위해 섹션별로 구분하여 작성
7. 핵심 내용은 불릿 포인트로 정리
8. 적절한 길이로 간결하게 작성

출력 형식:
## [주제명]
**핵심 요약**: [한 줄 요약]

### 기본 정보
- [핵심 사실 1]
- [핵심 사실 2]
- [핵심 사실 3]

### 주요 특징
- [특징 1]
- [특징 2]
- [특징 3]

### 역사적 의미
[간단한 의미 설명]

이제 주어진 주제에 대해 교육적 설명을 제공해주세요."""
                    
                    combined_prompt = f"{educational_prompt}\n\n사용자 질문: {question}\n\n위의 지침에 따라 답변해주세요:"
                
                # 프롬프트 기반 답변 생성
                prompt_based_answer = generate_prompt_based_answer(combined_prompt, question)
                logger.info("✅ 프롬프트 기반 답변 생성 완료")
                
                # BDI 결과에 프롬프트 기반 답변 추가 및 성공 상태로 변경
                result["final_answer"] = prompt_based_answer
                result["prompt_based"] = True
                result["success"] = True  # 성공 상태로 변경
                if "error" in result:
                    del result["error"]  # 에러 필드 완전히 제거
                
                logger.info(f"프롬프트 기반 답변을 BDI 결과에 통합하고 성공 상태로 변경 (타입: {result['result']['type']})")
                logger.info(f"result 객체 설정 완료: {result}")
                
            except Exception as e:
                logger.warning(f"프롬프트 기반 답변 생성 실패: {str(e)}")
                # 실패해도 result 객체는 설정되어 있음
        else:
            # 교육과정과 관련이 아닌 경우 에러 메시지
            if not is_korean_history_question:
                result["success"] = False
                result["error"] = "교육과정이 아닙니다."
                result["final_answer"] = "오류가 발생했습니다: 교육과정이 아닙니다."
                logger.info("교육과정과 관련이 아닌 질문으로 에러 처리")
            else:
                # 교육과정과 관련이지만 프롬프트 생성 실패
                result["success"] = False
                result["error"] = "질문을 이해할 수 없습니다."
                result["final_answer"] = "오류가 발생했습니다: 질문을 이해할 수 없습니다."
                logger.info("교육과정 관련이지만 프롬프트 생성 실패로 에러 처리")
        
        if result["success"]:
            # 대화 이력에 추가
            add_to_conversation_history(user_id, question, result["final_answer"])
            logger.info(f"사용자 {user_id} 응답 생성 완료")
        
        return result
        
    except Exception as e:
        logger.error(f"BDI 파이프라인 전체 오류: {str(e)}")
        return {"error": f"시스템 오류가 발생했습니다: {str(e)}"}

def generate_prompt_based_answer(prompt: str, question: str) -> str:
    """프롬프트 기반 답변 생성 - LLM과 chat_ui_prompt.txt 내용 사용"""
    try:
        # chat_ui_prompt.txt의 내용에서 관련 정보 추출
        question_lower = question.lower()
        relevant_facts = []
        
        logger.info(f"generate_prompt_based_answer 호출됨 - 질문: {question}")
        logger.info(f"prompt_data 개수: {len(prompt_data)}")
        
        # 교육과정 데이터에서 관련 사실 찾기
        for i, data_item in enumerate(prompt_data):
            # period에서 키워드 매칭 (19세기, 20세기 등)
            if '"period"' in data_item:
                period_match = re.search(r'"period":\s*"([^"]+)"', data_item)
                if period_match:
                    period_value = period_match.group(1).lower()
                    logger.info(f"데이터 {i} period: {period_value}")
                    # 질문의 키워드들이 period에 포함되어 있는지 확인
                    question_keywords = [word for word in question_lower.split() if len(word) > 1]
                    logger.info(f"질문 키워드들: {question_keywords}")
                    
                    # 19세기 관련 키워드 매칭 개선
                    if "19세기" in question_lower:
                        # 19세기 직접 매칭
                        if "19세기" in period_value:
                            logger.info(f"19세기 직접 매칭 성공: {period_value}")
                            relevant_facts.append(data_item)
                            continue
                        
                        # 19세기 연도 범위 매칭 (1800-1899)
                        year_match = re.search(r'(\d{4})', period_value)
                        if year_match:
                            year = int(year_match.group(1))
                            if 1800 <= year <= 1899:
                                logger.info(f"19세기 연도 매칭 성공: {period_value} ({year}년)")
                                relevant_facts.append(data_item)
                                continue
                        
                        # 19세기 연대 매칭 (1800년대, 1870년대 등)
                        decade_match = re.search(r'(\d{3})0년대', period_value)
                        if decade_match:
                            decade = int(decade_match.group(1))
                            if 180 <= decade <= 189:
                                logger.info(f"19세기 연대 매칭 성공: {period_value} ({decade}0년대)")
                                relevant_facts.append(data_item)
                                continue
                    
                    if any(keyword in period_value for keyword in question_keywords):
                        logger.info(f"period 매칭 성공: {period_value}")
                        relevant_facts.append(data_item)
                        continue
            
            # topic에서 키워드 매칭
            if '"topic"' in data_item:
                topic_match = re.search(r'"topic":\s*"([^"]+)"', data_item)
                if topic_match and topic_match.group(1).lower() in question_lower:
                    relevant_facts.append(data_item)
                    continue
            
            # subtopic에서 키워드 매칭
            if '"subtopic"' in data_item:
                subtopic_match = re.search(r'"subtopic":\s*"([^"]+)"', data_item)
                if subtopic_match and subtopic_match.group(1).lower() in question_lower:
                    relevant_facts.append(data_item)
                    continue
            
            # tags에서 키워드 매칭
            if '"tags"' in data_item:
                tags_match = re.search(r'"tags":\s*\[([^\]]+)\]', data_item)
                if tags_match:
                    tags_str = tags_match.group(1)
                    tags = [tag.strip().strip('"') for tag in tags_str.split(',')]
                    if any(tag.lower() in question_lower for tag in tags):
                        relevant_facts.append(data_item)
                        continue
            
            # text 내용에서도 키워드 매칭
            if '"text"' in data_item:
                text_match = re.search(r'"text":\s*"([^"]+)"', data_item)
                if text_match:
                    text_content = text_match.group(1).lower()
                    # 질문의 키워드들이 텍스트에 포함되어 있는지 확인
                    question_keywords = [word for word in question_lower.split() if len(word) > 1]
                    if any(keyword in text_content for keyword in question_keywords):
                        relevant_facts.append(data_item)
                        continue
        
        logger.info(f"찾은 관련 사실 개수: {len(relevant_facts)}")
        
        if relevant_facts:
            # 관련 사실들을 LLM에 전달하여 답변 생성
            context_parts = []
            for fact in relevant_facts[:5]:  # 최대 5개 사실 사용
                # text 추출
                text_match = re.search(r'"text":\s*"([^"]+)"', fact)
                if text_match:
                    context_parts.append(text_match.group(1))
            
            if context_parts:
                logger.info(f"LLM 답변 생성 시작: {len(context_parts)}개 사실 사용")
                
                # LLM을 사용하여 답변 생성
                from interface.llm_connector import LLMConnector
                llm = LLMConnector()
                
                # 컨텍스트 구성
                context = "\n".join(context_parts)
                
                # 시스템 프롬프트 (QA_prompt.txt 기반)
                system_prompt = f"""당신은 한국사 교육 튜터입니다. 주어진 교육과정 데이터를 바탕으로 학생들의 질문에 답변해주세요.

교육과정 데이터:
{context}

답변 규칙:
1. 주어진 교육과정 데이터만을 사용하여 답변
2. 교육적이고 정확한 역사적 사실에 기반
3. 고등학생이 이해할 수 있는 명확한 한국어로 작성
4. 역사적 맥락, 원인과 결과를 포함한 교육적 설명
5. 중요한 날짜, 인물, 사건을 정확히 언급
6. 역사적 의의와 더 넓은 역사적 주제와의 연결 설명
7. 관련 없는 내용은 추가하지 말 것
8. 답변이 교육과정에 없으면 "교육과정에서 해당 내용이 확인되지 않습니다."라고 명확히 표시

출력 형식:
{{"answer": "<교육적이고 명확한 한국어 답변>"}}"""

                # 사용자 질문
                user_prompt = f"질문: {question}\n\n위의 교육과정 데이터를 바탕으로 답변해주세요."
                
                # LLM 호출
                response = llm.ask(user_prompt, system_prompt)
                logger.info("LLM 답변 생성 완료")
                
                # 퀴즈 요청인지 확인
                quiz_keywords = ["퀴즈", "문제", "내줘", "만들어", "생성", "해줘"]
                is_quiz_request = any(keyword in question.lower() for keyword in quiz_keywords)
                
                if is_quiz_request:
                    # 퀴즈 요청인 경우 JSON 파싱 없이 그대로 반환
                    return response
                
                # 일반 답변인 경우 JSON 파싱 시도
                try:
                    import json
                    # JSON 형식으로 응답이 왔는지 확인
                    if response.strip().startswith('{') and response.strip().endswith('}'):
                        parsed_response = json.loads(response.strip())
                        if 'answer' in parsed_response:
                            return parsed_response['answer']
                    
                    # JSON 형식이 아니면 그대로 반환
                    return response
                except json.JSONDecodeError:
                    # JSON 파싱 실패시 원본 응답 반환
                    return response
        
        # 관련 사실이 없으면 기본 답변
        logger.warning("관련 사실을 찾을 수 없음")
        return "죄송합니다. 해당 주제에 대한 정보를 찾을 수 없습니다."
        
    except Exception as e:
        logger.warning(f"프롬프트 기반 답변 생성 실패: {str(e)}")
        return "죄송합니다. 답변을 생성할 수 없습니다."

# ==== FastAPI 엔드포인트 ====
class QueryInput(BaseModel):
    text: str
    user_id: Optional[str] = "default"
    
    @validator('text')
    def validate_text(cls, v):
        if not v or len(v.strip()) < 2:
            raise ValueError('질문은 2글자 이상이어야 합니다.')
        if len(v) > 1000:
            raise ValueError('질문은 1000글자 이하여야 합니다.')
        return v.strip()

class QueryResponse(BaseModel):
    success: bool
    message: Optional[str] = None
    error: Optional[str] = None
    data: Optional[Dict[str, Any]] = None

@app.get("/")
def root():
    return {
        "message": "BDI Tutor Chat API",
        "version": "1.0.0",
        "status": "running",
        "endpoints": {
            "prompt": "/prompt",
            "ask": "/ask (POST)",
            "health": "/health"
        }
    }

@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "active_sessions": len(user_sessions),
        "timestamp": "2024-01-01T00:00:00Z"
    }

@app.post("/ask", response_model=QueryResponse)
def ask_question(data: QueryInput):
    """사용자 질문을 처리하고 BDI 파이프라인을 실행합니다."""
    try:
        result = run_bdi_pipeline(data.text, data.user_id)
        
        if "error" in result:
            return QueryResponse(
                success=False,
                error=result["error"]
            )
        else:
            return QueryResponse(
                success=True,
                message="질문이 성공적으로 처리되었습니다.",
                data=result
            )
            
    except Exception as e:
        logger.error(f"API 엔드포인트 오류: {str(e)}")
        return QueryResponse(
            success=False,
            error=f"서버 내부 오류가 발생했습니다: {str(e)}"
        )

# ==== CLI 인터페이스 ====
def main():
    print("🎓 BDI Tutor Chat - CLI 모드")
    print("=" * 50)
    print("한국사 AI 튜터와 대화해보세요!")
    print("종료하려면 'quit' 또는 'exit'를 입력하세요.\n")
    
    user_id = "cli_user"
    
    while True:
        try:
            question = input("[You] ").strip()
            
            if question.lower() in ['quit', 'exit', '종료']:
                print("안녕히 가세요!")
                break
                
            if not question:
                print("질문을 입력해주세요.")
                continue
                
            print("AI가 답변을 생성하고 있습니다...")
            results = run_bdi_pipeline(question, user_id)
            
            if "error" in results:
                print(f"오류: {results['error']}")
                continue
                
            # 성공 응답 출력
            print("\n" + "="*50)
            print("[답변]")
            print(f"{results.get('final_answer', '답변을 생성할 수 없습니다.')}")
            
            print("\n🔍 [처리 과정]")
            print(f"의도: {results.get('intention', 'N/A')}")
            print(f"정제된 입력: {results.get('refined_input', 'N/A')}")
            
            result_data = results.get('result', {})
            if result_data.get('type') == 'answer':
                print(f"쿼리: {result_data.get('query', 'N/A')}")
            elif result_data.get('type') == 'desire':
                print(f"목표: {result_data.get('goal', 'N/A')}")
            elif result_data.get('type') == 'task':
                print(f"작업: {result_data.get('task', 'N/A')}")
                print(f"계획: {result_data.get('plan', [])}")
            
            print("="*50 + "\n")
            
        except KeyboardInterrupt:
            print("\n👋 안녕히 가세요!")
            break
        except Exception as e:
            print(f"❌ 예상치 못한 오류가 발생했습니다: {str(e)}")
            continue
    
from fastapi.responses import HTMLResponse

@app.get("/prompt", response_class=HTMLResponse)
def prompt_page():
    return """
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8"/>
        <title>BDI Tutor Chat</title>
        <style>
            body { 
                font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; 
                margin: 0; 
                padding: 20px; 
                background-color: #f5f5f5;
            }
            .container {
                max-width: 1200px;
                margin: 0 auto;
                background: white;
                border-radius: 10px;
                box-shadow: 0 2px 10px rgba(0,0,0,0.1);
                overflow: hidden;
                display: flex;
                min-height: 600px;
            }
            .main-content {
                flex: 1;
                display: flex;
                flex-direction: column;
            }
            .debug-sidebar {
                width: 350px;
                background: #f8f9fa;
                border-left: 2px solid #dee2e6;
                display: flex;
                flex-direction: column;
            }
            .header {
                background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                color: white;
                padding: 20px;
                text-align: center;
            }
            .header h1 {
                margin: 0;
                font-size: 24px;
            }
            .header p {
                margin: 5px 0 0 0;
                opacity: 0.9;
            }
            #chat-box { 
                border: none;
                padding: 20px; 
                height: 400px; 
                overflow-y: auto; 
                background: #fafafa;
                flex: 1;
            }
            .message {
                margin: 10px 0;
                padding: 10px 15px;
                border-radius: 15px;
                max-width: 80%;
                word-wrap: break-word;
            }
            .user { 
                background: #007bff;
                color: white;
                margin-left: auto;
                text-align: right;
            }
            .bot { 
                background: #e9ecef;
                color: #333;
                margin-right: auto;
            }
            .error {
                background: #dc3545;
                color: white;
            }
            .input-area {
                padding: 20px;
                border-top: 1px solid #eee;
                display: flex;
                gap: 10px;
            }
            #user-input {
                flex: 1;
                padding: 12px 15px;
                border: 1px solid #ddd;
                border-radius: 25px;
                outline: none;
                font-size: 14px;
            }
            #user-input:focus {
                border-color: #007bff;
                box-shadow: 0 0 0 2px rgba(0,123,255,0.25);
            }
            .send-btn {
                padding: 12px 25px;
                background: #007bff;
                color: white;
                border: none;
                border-radius: 25px;
                cursor: pointer;
                font-weight: bold;
                transition: background 0.3s;
            }
            .send-btn:hover {
                background: #0056b3;
            }
            .send-btn:disabled {
                background: #6c757d;
                cursor: not-allowed;
            }
            .loading {
                display: none;
                text-align: center;
                color: #666;
                font-style: italic;
            }
            .debug-sidebar-header {
                background: #495057;
                color: white;
                padding: 10px;
                text-align: center;
                font-weight: bold;
            }
            .debug-info {
                display: grid;
                grid-template-columns: 1fr;
                gap: 8px;
                margin: 10px;
            }
            .debug-item {
                background: #e9ecef;
                padding: 6px;
                border-radius: 3px;
                border-left: 3px solid #007bff;
                font-size: 11px;
            }
            .debug-item strong {
                color: #495057;
            }
            .debug-log {
                background: #000;
                color: #00ff00;
                padding: 10px;
                border-radius: 5px;
                margin: 10px;
                white-space: pre-wrap;
                word-wrap: break-word;
                height: 280px;
                overflow-y: auto;
                font-family: 'Courier New', monospace;
                font-size: 12px;
                line-height: 1.4;
            }
            
            /* 퀴즈 스타일링 */
            .quiz-container {
                background: white;
                border: 2px solid #e0e0e0;
                border-radius: 8px;
                padding: 20px;
                margin: 10px 0;
                box-shadow: 0 2px 8px rgba(0,0,0,0.1);
                max-width: 100%;
            }
            
            .quiz-title {
                font-weight: bold;
                font-size: 16px;
                color: #333;
                margin-bottom: 15px;
                border-bottom: 2px solid #007bff;
                padding-bottom: 8px;
            }
            
            .quiz-question {
                color: #0066cc;
                font-size: 15px;
                font-weight: 500;
                margin-bottom: 15px;
                line-height: 1.4;
            }
            
            .quiz-options {
                display: grid;
                grid-template-columns: 1fr 1fr;
                gap: 8px;
                margin-bottom: 15px;
            }
            
            .quiz-option {
                display: flex;
                align-items: center;
                padding: 8px 12px;
                background: #f8f9fa;
                border: 1px solid #dee2e6;
                border-radius: 4px;
                font-size: 14px;
                transition: background-color 0.2s;
            }
            
            .quiz-option:hover {
                background: #e9ecef;
            }
            
            .quiz-option.selected {
                background: #fff3cd;
                border-color: #ffc107;
            }
            
            .quiz-option.correct {
                background: #d4edda;
                border-color: #28a745;
            }
            
            .quiz-option.incorrect {
                background: #f8d7da;
                border-color: #dc3545;
            }
            
            .quiz-option-number {
                background: #007bff;
                color: white;
                border-radius: 50%;
                width: 24px;
                height: 24px;
                display: flex;
                align-items: center;
                justify-content: center;
                font-size: 12px;
                font-weight: bold;
                margin-right: 10px;
                flex-shrink: 0;
            }
            
            .quiz-option.correct .quiz-option-number {
                background: #28a745;
            }
            
            .quiz-option.incorrect .quiz-option-number {
                background: #dc3545;
            }
            
            .quiz-result {
                margin-top: 15px;
                padding: 15px;
                border-radius: 8px;
                border: 2px solid #dee2e6;
            }
            
            .quiz-feedback {
                margin-bottom: 15px;
                padding: 10px;
                border-radius: 5px;
                font-weight: bold;
                text-align: center;
            }
            
            .quiz-feedback.correct {
                background: #d4edda;
                border: 1px solid #c3e6cb;
                color: #155724;
            }
            
            .quiz-feedback.incorrect {
                background: #f8d7da;
                border: 1px solid #f5c6cb;
                color: #721c24;
            }
            
            .quiz-answer {
                background: #e9ecef;
                border: 1px solid #dee2e6;
                border-radius: 4px;
                padding: 10px;
                font-size: 14px;
            }
            
            .quiz-answer-label {
                font-weight: bold;
                color: #495057;
                margin-bottom: 5px;
            }
            
            .quiz-answer-content {
                color: #6c757d;
            }
            
            .quiz-next-btn {
                background: #dc3545;
                color: white;
                border: none;
                border-radius: 50%;
                width: 50px;
                height: 50px;
                font-size: 12px;
                font-weight: bold;
                cursor: pointer;
                float: right;
                margin-top: 10px;
                transition: background-color 0.3s;
            }
            
            .quiz-next-btn:hover {
                background: #c82333;
            }
        </style>
    </head>
    <body>
        <div class="container">
            <!-- 좌측 디버깅 사이드바 -->
            <div class="debug-sidebar">
                <div class="debug-sidebar-header">
                    🔍 BDI 디버그 로그
                </div>
                
                <div class="debug-info" id="debug-info">
                    <div class="debug-item">
                        <strong>시스템 상태:</strong> <span id="system-status">대기 중</span>
                    </div>
                    <div class="debug-item">
                        <strong>처리 시간:</strong> <span id="processing-time">-</span>
                    </div>
                    <div class="debug-item">
                        <strong>의도 분류:</strong> <span id="intention-type">-</span>
                    </div>
                    <div class="debug-item">
                        <strong>KB 상태:</strong> <span id="kb-status">-</span>
                    </div>
                </div>
                <div class="debug-log" id="debug-log">디버그 로그가 여기에 표시됩니다...</div>
            </div>
            
            <div class="main-content">
                <div class="header">
                    <h1>🎓 BDI Tutor Chat</h1>
                    <p>한국사 AI 튜터와 대화해보세요</p>
                </div>
                
                <div id="chat-box">
                    <div class="message bot">
                        안녕하세요! 한국사 AI 튜터입니다. 궁금한 한국사 질문을 해주세요.
                    </div>
                </div>
                
                <div class="loading" id="loading">AI가 답변을 생성하고 있습니다...</div>
                
                <div class="input-area">
                    <input type="text" id="user-input" placeholder="한국사 질문을 입력하세요..." />
                    <button class="send-btn" id="send-btn">전송</button>
                </div>
            </div>
        </div>

        <script>
            // 전역 변수
            var debugLogs = [];
            var quizHistory = []; // 퀴즈 히스토리 추적
            var currentQuizTopic = ''; // 현재 퀴즈 주제
            
            // 디버그 로그 함수들
            function startDebugging() {
                debugLogs = [];
                var debugLog = document.getElementById("debug-log");
                if (debugLog) {
                    debugLog.textContent = "디버깅 시작...\\n";
                }
            }
            
            function addDebugLog(message) {
                var debugLog = document.getElementById("debug-log");
                if (!debugLog) return;
                
                var timestamp = new Date().toLocaleTimeString();
                var logEntry = "[" + timestamp + "] " + message;
                debugLogs.push(logEntry);
                debugLog.textContent = debugLogs.join("\\n");
                debugLog.scrollTop = debugLog.scrollHeight;
            }
            
            // 메시지 추가 함수
            function addMessage(text, type) {
                var chatBox = document.getElementById("chat-box");
                if (!chatBox) return;
                
                var messageDiv = document.createElement("div");
                messageDiv.className = "message " + type;
                messageDiv.textContent = text;
                chatBox.appendChild(messageDiv);
                chatBox.scrollTop = chatBox.scrollHeight;
            }
            
            // 퀴즈 HTML 생성 함수
            function createQuizHTML(quizContent, quizData) {
                var question = '';
                var answer = '';
                var options = [];
                var correctAnswerNumber = 0;
                
                // 구조화된 퀴즈 데이터가 있으면 사용
                if (quizData && quizData.success) {
                    question = quizData.question || '';
                    answer = quizData.answer || '';
                    options = quizData.options || [];
                    
                    // 정답 번호 추출 (한글 숫자 기호 지원)
                    var answerMatch = answer.match(/^([①②③④⑤⑥⑦⑧⑨⑩]|\d+)/) || answer.match(/(\d+)\s*번/) || answer.match(/(\d+)\s*-/);
                    if (answerMatch) {
                        var answerSymbol = answerMatch[1];
                        // 한글 숫자 기호를 숫자로 변환
                        var symbolToNumber = {
                            '①': 1, '②': 2, '③': 3, '④': 4, '⑤': 5,
                            '⑥': 6, '⑦': 7, '⑧': 8, '⑨': 9, '⑩': 10
                        };
                        if (symbolToNumber[answerSymbol]) {
                            correctAnswerNumber = symbolToNumber[answerSymbol];
                        } else {
                            correctAnswerNumber = parseInt(answerSymbol);
                        }
                    }
                    console.log('정답 문자열:', answer, '추출된 번호:', correctAnswerNumber);
                } else {
                    // 기존 방식으로 파싱
                    var lines = quizContent.split('\\n');
                    
                    for (var i = 0; i < lines.length; i++) {
                        var line = lines[i].trim();
                        if (line.startsWith('문제:')) {
                            question = line.replace('문제:', '').trim();
                        } else if (line.startsWith('정답')) {
                            answer = line.replace(/정답.*?:/, '').trim();
                            // 정답 번호 추출 (한글 숫자 기호 지원)
                            var answerMatch = answer.match(/^([①②③④⑤⑥⑦⑧⑨⑩]|\d+)/);
                            if (answerMatch) {
                                var answerSymbol = answerMatch[1];
                                // 한글 숫자 기호를 숫자로 변환
                                var symbolToNumber = {
                                    '①': 1, '②': 2, '③': 3, '④': 4, '⑤': 5,
                                    '⑥': 6, '⑦': 7, '⑧': 8, '⑨': 9, '⑩': 10
                                };
                                if (symbolToNumber[answerSymbol]) {
                                    correctAnswerNumber = symbolToNumber[answerSymbol];
                                } else {
                                    correctAnswerNumber = parseInt(answerSymbol);
                                }
                            }
                        } else if (line.match(/^[①②③④⑤⑥⑦⑧⑨⑩]/)) {
                            options.push(line);
                        }
                    }
                }
                
                // 기본 옵션 생성 (만약 파싱된 옵션이 없다면)
                if (options.length === 0) {
                    options = [
                        '① 구현중',
                        '② 구현중', 
                        '③ 구현중',
                        '④ 구현중',
                        '⑤ 구현중'
                    ];
                    correctAnswerNumber = 1; // 기본 정답
                }
                
                var quizHTML = '<div class="quiz-container" data-correct-answer="' + correctAnswerNumber + '">';
                quizHTML += '<div class="quiz-title">문제 1</div>';
                quizHTML += '<div class="quiz-question">' + (question || '다음 중 올바른 답을 선택하세요.') + '</div>';
                quizHTML += '<div class="quiz-options">';
                
                for (var j = 0; j < options.length; j++) {
                    var optionText = options[j].replace(/^[①②③④⑤⑥⑦⑧⑨⑩]\\s*/, '');
                    var optionNumber = j + 1;
                    quizHTML += '<div class="quiz-option" data-option="' + optionNumber + '" onclick="selectQuizOption(this)">';
                    quizHTML += '<div class="quiz-option-number">' + optionNumber + '</div>';
                    quizHTML += '<span>' + optionText + '</span>';
                    quizHTML += '</div>';
                }
                
                quizHTML += '</div>';
                
                // 정답 표시 영역 (처음에는 숨김)
                quizHTML += '<div class="quiz-result" style="display: none;">';
                quizHTML += '<div class="quiz-feedback"></div>';
                quizHTML += '<div class="quiz-answer">';
                quizHTML += '<div class="quiz-answer-label">정답:</div>';
                quizHTML += '<div class="quiz-answer-content">' + (answer || '정답 정보가 없습니다.') + '</div>';
                quizHTML += '</div>';
                quizHTML += '</div>';
                
                quizHTML += '<button class="quiz-next-btn" onclick="nextQuiz()" style="display: none;">다음</button>';
                quizHTML += '</div>';
                
                return quizHTML;
            }
            
            // 퀴즈 메시지 추가 함수
            function addQuizMessage(quizContent, quizData) {
                var chatBox = document.getElementById("chat-box");
                if (!chatBox) return;
                
                var messageDiv = document.createElement("div");
                messageDiv.className = "message bot";
                messageDiv.innerHTML = createQuizHTML(quizContent, quizData);
                chatBox.appendChild(messageDiv);
                chatBox.scrollTop = chatBox.scrollHeight;
            }
            
            
            // 퀴즈 답안 선택 함수
            function selectQuizOption(selectedOption) {
                console.log('답안 선택됨:', selectedOption);
                
                var quizContainer = selectedOption.closest('.quiz-container');
                var correctAnswer = parseInt(quizContainer.getAttribute('data-correct-answer'));
                var selectedAnswer = parseInt(selectedOption.getAttribute('data-option'));
                var allOptions = quizContainer.querySelectorAll('.quiz-option');
                var resultDiv = quizContainer.querySelector('.quiz-result');
                var feedbackDiv = quizContainer.querySelector('.quiz-feedback');
                var nextBtn = quizContainer.querySelector('.quiz-next-btn');
                
                console.log('정답 번호:', correctAnswer);
                console.log('선택한 답안:', selectedAnswer);
                
                // 모든 옵션 비활성화
                allOptions.forEach(function(option) {
                    option.style.pointerEvents = 'none';
                    option.classList.remove('selected', 'correct', 'incorrect');
                });
                
                // 선택된 옵션 표시
                selectedOption.classList.add('selected');
                
                // 정답 표시
                var correctOption = quizContainer.querySelector('[data-option="' + correctAnswer + '"]');
                if (correctOption) {
                    correctOption.classList.add('correct');
                }
                
                // 정답/오답 판정
                if (selectedAnswer === correctAnswer) {
                    selectedOption.classList.add('correct');
                    feedbackDiv.innerHTML = '<div class="feedback-correct">✅ 정답입니다!</div>';
                    feedbackDiv.className = 'quiz-feedback correct';
                } else {
                    selectedOption.classList.add('incorrect');
                    feedbackDiv.innerHTML = '<div class="feedback-incorrect">❌ 틀렸습니다. 정답은 ' + correctAnswer + '번입니다.</div>';
                    feedbackDiv.className = 'quiz-feedback incorrect';
                }
                
                // 결과 표시
                resultDiv.style.display = 'block';
                nextBtn.style.display = 'block';
                
                console.log('결과 표시 완료');
            }
            
            // 다음 퀴즈 함수
            function nextQuiz() {
                console.log('다음 퀴즈 요청됨');
                addDebugLog('다음 퀴즈 생성 요청');
                
                // 현재 퀴즈를 히스토리에 추가
                var currentQuiz = document.querySelector('.quiz-container');
                if (currentQuiz) {
                    var question = currentQuiz.querySelector('.quiz-question').textContent;
                    quizHistory.push(question);
                    console.log('퀴즈 히스토리에 추가:', question);
                    addDebugLog('퀴즈 히스토리 업데이트: ' + quizHistory.length + '개 문제');
                }
                
                // 새로운 퀴즈 생성 요청
                generateNextQuiz();
            }
            
            // 다음 퀴즈 생성 함수
            function generateNextQuiz() {
                addDebugLog('새로운 퀴즈 생성 중...');
                
                // 히스토리 정보를 포함한 요청 메시지 생성
                var historyInfo = '';
                if (quizHistory.length > 0) {
                    historyInfo = ' (이미 나온 문제들: ' + quizHistory.slice(-3).join(', ') + ')';
                }
                
                var nextQuizRequest = '다음 문제를 만들어주세요' + historyInfo;
                if (currentQuizTopic) {
                    nextQuizRequest = currentQuizTopic + '에 대한 ' + nextQuizRequest;
                }
                
                console.log('퀴즈 요청 메시지:', nextQuizRequest);
                addDebugLog('퀴즈 요청: ' + nextQuizRequest);
                
                // 서버에 요청
                fetch("/ask", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ 
                        text: nextQuizRequest,
                        user_id: "web_user"
                    })
                })
                .then(function(response) {
                    return response.json();
                })
                .then(function(data) {
                    if (data.success) {
                        var bdi = data.data || {};
                        var botMessage = data.data["final_answer"] || "새로운 문제를 생성했습니다.";
                        
                        // 퀴즈 타입인지 확인
                        if (bdi.result && bdi.result.type === "quiz") {
                            var quizData = bdi.result.quiz_data || null;
                            addQuizMessage(botMessage, quizData);
                            addDebugLog("새로운 퀴즈 생성 완료");
                        } else {
                            addMessage(botMessage, "bot");
                            addDebugLog("일반 답변: " + botMessage);
                        }
                    } else {
                        addMessage("퀴즈 생성 중 오류가 발생했습니다: " + data.error, "error");
                        addDebugLog("퀴즈 생성 오류: " + data.error);
                    }
                })
                .catch(function(error) {
                    addMessage("네트워크 오류가 발생했습니다.", "error");
                    addDebugLog("네트워크 오류: " + error.message);
                });
            }
            
            // 전송 함수
            function sendMessage() {
                console.log("sendMessage 함수 호출됨");
                
                startDebugging();
                addDebugLog("sendMessage 함수 호출됨");
                
                var userInput = document.getElementById("user-input");
                if (!userInput) {
                    console.error("userInput 요소를 찾을 수 없습니다!");
                    addDebugLog("userInput 요소를 찾을 수 없습니다!");
                    return;
                }
                
                var message = userInput.value.trim();
                console.log("입력된 메시지:", message);
                addDebugLog("입력된 메시지: " + message);
                
                if (!message) {
                    console.log("메시지가 비어있습니다.");
                    addDebugLog("메시지가 비어있습니다.");
                    return;
                }
                
                console.log("sendMessage 처리 시작:", message);
                addDebugLog("메시지 처리 시작");

                // 사용자 메시지 표시
                addMessage(message, "user");
                userInput.value = "";
                
                // 서버 요청
                addDebugLog("서버 요청 전송 중...");
                var t0 = Date.now();
                
                fetch("/ask", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ 
                        text: message,
                        user_id: "web_user"
                    })
                })
                .then(function(response) {
                    return response.json();
                })
                .then(function(data) {
                    var elapsed = Date.now() - t0;
                    addDebugLog("처리 시간: " + elapsed + "ms");
                    
                    if (data.success) {
                        var bdi = data.data || {};
                        
                        // BDI 플로우 정보 표시
                        addDebugLog("=== BDI 플로우 결과 ===");
                        if (bdi.intention) {
                            addDebugLog("의도 분류: " + bdi.intention);
                        }
                        if (bdi.refined_input) {
                            addDebugLog("정제된 입력: " + bdi.refined_input);
                        }
                        
                        // 프롬프트 기반 정보 표시
                        if (bdi.prompt_based) {
                            addDebugLog("=== 프롬프트 기반 답변 ===");
                            addDebugLog("프롬프트 기반 답변 생성됨");
                        }
                        
                        // 결과 정보 표시
                        addDebugLog("=== 최종 결과 ===");
                        if (bdi.result) {
                            addDebugLog("결과 타입: " + bdi.result.type);
                            if (bdi.result.query) {
                                addDebugLog("KQML 쿼리: " + bdi.result.query);
                            }
                            if (bdi.result.goal) {
                                addDebugLog("설정된 목표: " + bdi.result.goal);
                            }
                            if (bdi.result.plan && bdi.result.plan.length > 0) {
                                addDebugLog("생성된 계획 (" + bdi.result.plan.length + "단계):");
                                for (var i = 0; i < Math.min(bdi.result.plan.length, 3); i++) {
                                    addDebugLog("  " + (i+1) + ". " + bdi.result.plan[i]);
                                }
                                if (bdi.result.plan.length > 3) {
                                    addDebugLog("  ... 및 " + (bdi.result.plan.length - 3) + "단계 더");
                                }
                            }
                        }
                        
                        var botMessage = data.data["final_answer"] || "답변을 생성했습니다.";
                        
                        // 퀴즈 타입인지 확인
                        if (bdi.result && bdi.result.type === "quiz") {
                            var quizData = bdi.result.quiz_data || null;
                            
                            // 퀴즈 주제 추적 (첫 번째 퀴즈인 경우)
                            if (quizHistory.length === 0) {
                                // 사용자 입력에서 주제 추출
                                var userInput = document.getElementById("user-input");
                                if (userInput) {
                                    var inputValue = userInput.value.trim();
                                    if (inputValue) {
                                        // "퀴즈", "문제", "내줘" 등을 제거하고 주제 추출
                                        currentQuizTopic = inputValue.replace(/[퀴즈|문제|내줘|만들어|생성|해줘]/g, '').trim();
                                        if (currentQuizTopic) {
                                            addDebugLog("퀴즈 주제 설정: " + currentQuizTopic);
                                        }
                                    }
                                }
                            }
                            
                            addQuizMessage(botMessage, quizData);
                            addDebugLog("퀴즈 렌더링: " + botMessage);
                        } else {
                            addMessage(botMessage, "bot");
                            addDebugLog("최종 답변: " + botMessage);
                        }
                    } else {
                        addMessage("오류: " + data.error, "error");
                        addDebugLog("서버 오류: " + data.error);
                    }
                })
                .catch(function(error) {
                    addMessage("네트워크 오류가 발생했습니다.", "error");
                    var errorMsg = error && error.message ? error.message : error;
                    addDebugLog("네트워크 오류: " + errorMsg);
                });
            }
            
            // DOM 로드 완료 후 초기화
            document.addEventListener("DOMContentLoaded", function() {
                console.log("DOM 로드 완료");
                
                // 입력 필드 이벤트 리스너
                var userInput = document.getElementById("user-input");
                if (userInput) {
                    userInput.addEventListener("keypress", function(e) {
                        if (e.key === "Enter") {
                            console.log("Enter 키 감지");
                            sendMessage();
                        }
                    });
                }
                
                // 전송 버튼 이벤트 리스너
                var sendBtn = document.getElementById("send-btn");
                if (sendBtn) {
                    sendBtn.addEventListener("click", function(e) {
                        console.log("전송 버튼 클릭");
                        e.preventDefault();
                        sendMessage();
                    });
                }
                
                // 디버그 로그 초기화
                var debugLog = document.getElementById("debug-log");
                if (debugLog) {
                    debugLog.textContent = "디버그 로그가 여기에 표시됩니다...\\n";
                }
                
                console.log("초기화 완료");
            });
        </script>
    </body>
    </html>
    """

if __name__ == "__main__":
    main()
