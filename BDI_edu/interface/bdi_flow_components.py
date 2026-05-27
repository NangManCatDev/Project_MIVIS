#!/usr/bin/env python3
"""
BDI 시스템 플로우차트 컴포넌트들
플로우차트에 맞춘 각 모듈 구현
"""

import logging
from typing import Dict, Any, Optional, List
from .nl2kqml import nl_to_kqml
from .kqml2nl import kqml_to_nl
from belief.knowledge_base import build_kb
from belief.state_manager import StateManager
from desire.goal_manager import GoalManager
from desire.curriculum import Curriculum
from desire.progress_tracker import ProgressTracker
from intention.planner import Planner
from intention.executor import Executor
from intention.feedback_agent import FeedbackAgent

logger = logging.getLogger(__name__)

class InputRefiner:
    """입력 메시지 정제"""
    def refine(self, message: str) -> str:
        """사용자 입력을 정제합니다"""
        # 기본적인 입력 정제
        refined = message.strip()
        
        # 특수문자 정리
        refined = refined.replace('\n', ' ').replace('\t', ' ')
        
        # 연속 공백 제거
        while '  ' in refined:
            refined = refined.replace('  ', ' ')
        
        logger.info(f"입력 정제: '{message}' → '{refined}'")
        return refined

class CoreferenceResolver:
    """간단 지시어(그/그녀/그 시기 등) 해소기"""
    def __init__(self):
        self.entities = [
            "이순신", "세종", "세종대왕", "이성계", "정도전", "신사임당", "이황", "이이",
            "김구", "안중근", "윤봉길",
            "임진왜란", "동학농민운동", "3.1운동", "광복절", "한글창제", "훈민정음반포", "조선 건국"
        ]
        self.pronouns = ["그에 대한", "그에 관해", "그에 대해", "그는", "그녀는", "그", "그녀", "그 사람",
                          "그 시기", "그때", "그 당시", "그 사건", "그 일"]

    def _pick_focus_from_context(self, context: str) -> str | None:
        if not context:
            return None
        # 가장 최근 등장하는 엔티티를 선택
        last_pos = -1
        last_ent = None
        for ent in self.entities:
            pos = context.rfind(ent)
            if pos > last_pos:
                last_pos = pos
                last_ent = ent
        return last_ent

    def resolve(self, message: str, context: str | None) -> str:
        if not message:
            return message
        if not context:
            return message
        # 지시어가 포함된 경우에만 치환
        if not any(p in message for p in self.pronouns):
            return message
        focus = self._pick_focus_from_context(context)
        if not focus:
            return message
        resolved = message
        # 주제 지시어를 focus로 치환
        replacements = {
            "그에 대한": f"{focus}에 대한",
            "그에 관해": f"{focus}에 관해",
            "그에 대해": f"{focus}에 대해",
            "그 사람": focus,
            "그녀는": focus,
            "그는": focus,
            "그녀": focus,
            "그": focus,
            "그 시기": f"{focus} 시기",
            "그때": f"{focus} 당시",
            "그 당시": f"{focus} 당시",
            "그 사건": focus,
            "그 일": focus
        }
        for k, v in replacements.items():
            resolved = resolved.replace(k, v)
        logger.info(f"지시어 해소: '{message}' -> '{resolved}' (focus={focus})")
        return resolved

class IntentionClassifier:
    """LLM 기반 메시지 의도 분석"""
    
    def __init__(self):
        from .kqml2nl import get_connector
        self.llm = get_connector()
    
    def classify(self, message: str) -> str:
        """LLM을 사용하여 메시지 의도를 분류합니다"""
        if len(message.strip()) < 2:
            logger.info("의도 분류: incorrect - 입력이 너무 짧음")
            return "incorrect"
        
        try:
            system_prompt = """당신은 사용자의 메시지 의도를 분류하는 전문가입니다. 주어진 메시지를 분석하여 다음 중 하나의 의도로 분류해주세요:

의도 분류:
- question: 일반적인 질문 (예: "흥선대원군에 대해 알려줘", "이순신은 누구야")
- quiz: 퀴즈/문제 요청 (예: "흥선대원군 퀴즈", "이순신 문제 내줘")
- where: 장소/위치 질문 (예: "강화도 어디있어?", "임진왜란 어디서 일어났어?", "지도 보여줘")
- summarize: 요약 요청 (예: "임진왜란 요약해줘")
- compare: 비교 요청 (예: "세종과 태종 비교")
- why: 원인/이유 질문 (예: "임진왜란 왜 일어났어?")
- how: 과정/방법 질문 (예: "한글 어떻게 만들어졌어?")
- when: 시기/연도 질문 (예: "임진왜란 언제 일어났어?")
- who: 인물 질문 (예: "이순신은 누구야?")
- desire: 욕구/희망 표현 (예: "한국사 배우고 싶어")
- task: 작업/행동 요청 (예: "다음 단계 진행해줘")
- function: 시스템 함수 호출 (예: "현재 시간 알려줘")
- static_text: 도움말/사용법 요청 (예: "도움말", "사용법")
- incorrect: 잘못된 입력

중요한 구분:
- "흥선대원군에 대해 알려줘" → question (일반 질문)
- "흥선대원군 퀴즈" → quiz (퀴즈 요청)
- "흥선대원군 문제 내줘" → quiz (퀴즈 요청)

답변은 반드시 위의 의도 중 하나만 출력하세요."""

            user_prompt = f"다음 메시지의 의도를 분류해주세요: {message}"
            
            response = self.llm.ask(user_prompt, system_prompt)
            intention = response.strip().lower()
            
            # 유효한 의도인지 확인
            valid_intentions = [
                "question", "quiz", "where", "summarize", "compare", "why", "how", 
                "when", "who", "desire", "task", "function", "static_text", "incorrect"
            ]
            
            if intention in valid_intentions:
                logger.info(f"LLM 의도 분류: {intention} - {message}")
                return intention
            else:
                logger.warning(f"LLM 의도 분류 실패, 기본값 사용: {intention}")
                return "question"
                
        except Exception as e:
            logger.error(f"LLM 의도 분류 실패: {str(e)}")
            # 폴백: 기본 키워드 매칭
            return self._fallback_classify(message)
    
    def _fallback_classify(self, message: str) -> str:
        """LLM 실패 시 키워드 매칭으로 폴백"""
        message_lower = message.lower()
        
        if any(k in message_lower for k in ["퀴즈", "문제", "내줘", "테스트", "모의고사", "실력", "시험 봐", "시험 보"]):
            return "quiz"
        if any(k in message_lower for k in ["어디", "위치", "장소", "지도", "지도 보여줘", "지도 보여", "지도 봐"]):
            return "where"
        if any(k in message_lower for k in ["요약", "정리"]):
            return "summarize"
        if any(k in message_lower for k in ["비교", "차이"]):
            return "compare"
        if any(k in message_lower for k in ["왜", "원인", "이유"]):
            return "why"
        if any(k in message_lower for k in ["어떻게", "과정", "절차"]):
            return "how"
        if any(k in message_lower for k in ["언제", "연도", "년도"]):
            return "when"
        if any(k in message_lower for k in ["누구", "인물"]):
            return "who"
        if any(k in message_lower for k in ["시간", "현재시각", "서버상태"]):
            return "function"
        if any(k in message_lower for k in ["도움말", "사용법", "help"]):
            return "static_text"
        
        return "question"

def generate_conversational_suggestion(answer: str, reference_info: str = None, context: str = None, question: str = None) -> str:
    """
    대화형 튜터링 제안 생성 (일반화된 함수)
    
    Args:
        answer: 제공한 답변
        reference_info: 참고 자료 (우선순위 높음)
        context: 컨텍스트 정보 (참고 자료가 없을 때 사용)
        question: 사용자 질문 (서사형 경로 제안 생성에 사용)
        
    Returns:
        제안 텍스트 (없으면 빈 문자열)
    """
    try:
        from .kqml2nl import get_connector
        connector = get_connector()
        
        # reference 정보 우선 사용
        ref_content = reference_info if reference_info else (context if context else "")
        
        if not ref_content:
            logger.debug("참고 자료가 없어 대화형 제안을 생성하지 않습니다.")
            return ""
        
        suggestion_prompt = f"""당신은 한국사 교육 튜터입니다. 다음 답변을 제공한 후, 학생을 이끌어가는 구체적이고 서사형인 제안을 1-2개 해주세요.

제공한 답변: {answer}

사용자 질문: {question if question else "질문 정보 없음"}

참고 자료:
{ref_content}

규칙:
1. 제안은 반드시 참고 자료에 있는 내용만 기반으로 해야 합니다
2. 자연스럽고 친근한 톤으로 작성
3. 추상적이지 않고 구체적인 서사형 경로로 제안하세요
4. 제안 예시 (좋은 예시):
   - "강화도 조약 → 조미수호통상조약 → 청·일 경쟁으로 이어지는 흐름 보기"
   - "운요호 사건부터 강화도 조약 체결까지의 과정 자세히 알아보기"
   - "이 조약 이후 일본의 조선 침략 과정 살펴보기"
   - "이 시기 청나라와 일본의 동아시아 패권 경쟁 맥락 이해하기"
5. 제안 예시 (나쁜 예시 - 피해야 할 것):
   - "어떠한 영향을 미쳤는지" (너무 추상적)
   - "관련된 다른 사건들도 알아보시겠어요?" (구체적이지 않음)
   - "이 주제에 대해 더 자세히 설명해드릴까요?" (모호함)
6. 참고 자료에 없는 내용은 제안하지 마세요
7. 1-2개 정도의 제안만 제공
8. 화살표(→)를 사용하여 역사적 흐름을 보여주는 것이 좋습니다

출력 형식:
---

💡 **다음 단계 제안**
[구체적이고 서사형인 학습 경로 제안 1-2개]"""
        
        suggestion = connector.ask_with_fallback(
            prompt=suggestion_prompt,
            system="당신은 한국사 교육 튜터입니다. 학생을 이끌어가는 구체적이고 서사형인 제안을 해주세요.",
            fallback_response=""
        )
        
        if suggestion and suggestion.strip():
            # 중복된 "다음 단계 제안" 헤더 제거
            suggestion = suggestion.replace("💡 **다음 단계 제안**", "").replace("다음 단계 제안", "").strip()
            if suggestion.startswith("---"):
                suggestion = suggestion.replace("---", "").strip()
            
            logger.info("대화형 제안 생성 완료")
            return suggestion
        else:
            return ""
            
    except Exception as e:
        logger.warning(f"대화형 제안 생성 실패: {str(e)}")
        return ""

class QAAgent:
    """고객 Goal 분석 및 분류 - 질문 처리"""
    
    def __init__(self):
        self.kb_engine = None
        self._init_kb()
    
    def _init_kb(self):
        """지식베이스 초기화 - 이미 로드된 NEO 엔진 공유 우선"""
        try:
            try:
                from .chat_ui import neo_kb_loader
                if neo_kb_loader:
                    self.kb_engine = neo_kb_loader.get_engine()
                    logger.info("QA Agent: 공유된 NEO 엔진 사용")
                    return
            except Exception:
                pass
            self.kb_engine = build_kb()
            logger.info("QA Agent 지식베이스 초기화 완료")
        except Exception as e:
            logger.error(f"QA Agent 지식베이스 초기화 실패: {str(e)}")
            self.kb_engine = None
    
    def _llm_direct_answer(self, question: str, context: Optional[str] = None,
                           pdf_context: Optional[str] = None) -> Dict[str, Any]:
        """NEO RAG / KQML 모두 실패 시(또는 참조 PDF가 있을 때) LLM으로 직접 답변 생성"""
        try:
            from .kqml2nl import get_connector
            connector = get_connector()

            has_pdf = bool(pdf_context and pdf_context.strip())
            context_section = ""
            if has_pdf:
                context_section += f"\n\n# 참고 PDF 자료 (1차 근거 — 이 내용을 우선 사용)\n{pdf_context}"
            if context and context.strip():
                context_section += f"\n\n# 이전 대화 맥락\n{context}"

            if has_pdf:
                system_prompt = """당신은 학습자가 올린 PDF 자료를 근거로 답하는 대화형 튜터입니다.

답변 원칙:
1. 제공된 '참고 PDF 자료'를 1차 근거로 삼아 정확하게 설명하세요.
2. PDF 자료에 근거한 문장은 끝에 (p.숫자) 형식으로 출처 페이지를 표기하세요.
3. PDF에 없는 내용으로 보충할 때는 일반 지식임을 자연스럽게 구분해 설명하세요.
4. 고등학생도 이해하기 쉬운 한국어로, 원인-사건-결과 흐름으로 설명하세요.
5. 이전 대화 맥락이 있으면 연결하여 설명하세요."""
            else:
                system_prompt = """당신은 한국사 교육 전문가이자 대화형 튜터입니다.
학생의 질문에 대해 역사적으로 정확하고 교육적인 답변을 한국어로 제공하세요.

답변 원칙:
1. 역사적 사실에 근거한 정확한 설명
2. 고등학생이 이해하기 쉬운 언어
3. 원인-사건-결과의 흐름으로 설명
4. 이전 대화 맥락이 있으면 연결하여 설명
5. 모호한 질문도 가장 합리적인 의도로 해석하여 답변"""

            user_prompt = f"""다음 질문에 답변해주세요:{context_section}

# 질문
{question}

위 자료에 기반하여 교육적인 답변을 작성해주세요."""

            answer = connector.ask_with_fallback(
                prompt=user_prompt,
                system=system_prompt,
                fallback_response="죄송합니다. 지금은 해당 질문에 답변하기 어렵습니다. 더 구체적으로 질문해주세요."
            )

            if answer and answer.strip():
                logger.info(f"LLM 직접 답변 생성 성공: {question[:50]}")
                # 대화형 제안 추가
                suggestion = generate_conversational_suggestion(answer, context=context, question=question)
                if suggestion:
                    answer = answer + "\n\n" + suggestion
                return {"type": "answer", "content": answer, "source": "llm_direct"}
            else:
                return {"type": "error", "message": "답변을 생성하지 못했습니다."}
        except Exception as e:
            logger.error(f"LLM 직접 답변 실패: {str(e)}")
            return {"type": "error", "message": f"질문 처리 중 오류가 발생했습니다: {str(e)}"}

    def process(self, question: str, context: Optional[str] = None,
                pdf_context: Optional[str] = None) -> Dict[str, Any]:
        """질문을 처리합니다.

        pdf_context: 사용자가 튜터에서 참조 선택한 PDF의 검색 결과. 있으면 NEO/KQML 경로
        (답변 생성에 context를 거의 쓰지 않음) 대신 해당 PDF를 1차 근거로 직접 답변한다.
        """
        logger.info(f"QA Agent 처리: {question}")

        if pdf_context and pdf_context.strip():
            logger.info("QA Agent: 참조 PDF를 1차 근거로 직접 답변 (NEO/KQML 우회)")
            return self._llm_direct_answer(question, context, pdf_context=pdf_context)

        if not self.kb_engine:
            # KB가 없어도 LLM 직접 답변 시도
            logger.warning("지식베이스 없음 - LLM 직접 답변으로 전환")
            return self._llm_direct_answer(question, context)

        try:
            # 먼저 NEO RAG 폴백 시도
            try:
                from .chat_ui import neo_rag, neo_kb_loader
                if neo_rag and neo_kb_loader:
                    conv = neo_rag.convert_to_neo_query(question)
                    if conv and conv.get("success"):
                        q = conv["query"]
                        exec_res = neo_kb_loader.get_engine().query_simple(q)
                        if exec_res:
                            nl = neo_rag.convert_neo_result_to_nl({"success": True, "results": exec_res, "query": q})
                            if nl and nl != "관련 정보를 찾을 수 없습니다.":
                                logger.info("NEO RAG 폴백 성공")

                                # 대화형 제안 추가 (일반화된 함수 사용)
                                try:
                                    # exec_res에서 reference 정보 추출
                                    reference_info = ""
                                    if exec_res:
                                        try:
                                            fact_strings = [str(r.get("fact_string", "")) for r in exec_res[:3] if isinstance(r, dict)]
                                            reference_info = "\n".join(fact_strings)
                                        except:
                                            reference_info = str(exec_res)[:500]  # 최대 500자

                                    suggestion = generate_conversational_suggestion(nl, reference_info=reference_info, question=question)
                                    if suggestion:
                                        nl = nl + "\n\n" + suggestion
                                except Exception as sug_e:
                                    logger.warning(f"NEO RAG 대화형 제안 생성 실패: {str(sug_e)}")

                                return {"type": "answer", "content": nl, "query": q, "results": exec_res}
            except Exception as fe:
                logger.warning(f"NEO RAG 폴백 실패: {str(fe)}")

            # NEO RAG 폴백 실패 시 기본 KQML 방식 시도
            atom = nl_to_kqml(question)
            if atom is None:
                logger.info("KQML 변환 실패 - LLM 직접 답변으로 전환")
                return self._llm_direct_answer(question, context)

            # KB 쿼리 실행
            results = self.kb_engine.query(atom)
            if not results or len(results) == 0:
                logger.info("KB 쿼리 결과 없음 - LLM 직접 답변으로 전환")
                return self._llm_direct_answer(question, context)

            # KQML → NL 변환
            from .chat_ui import _substitute_atom
            substituted_atom = _substitute_atom(atom, results[0])
            # 대화 컨텍스트가 있으면 LLM 변환에 전달
            answer = kqml_to_nl(substituted_atom, context=context)

            # 대화형 제안 추가 (일반화된 함수 사용)
            # results에서 reference 정보 추출 시도
            reference_info = None
            if results and len(results) > 0:
                # results에서 텍스트 정보 추출 시도
                try:
                    result_str = str(results[0])
                    if "text" in result_str.lower() or "source" in result_str.lower():
                        reference_info = result_str
                except:
                    pass

            # 대화형 제안 생성 (reference 정보가 있으면)
            if reference_info or context:
                suggestion = generate_conversational_suggestion(answer, reference_info=reference_info, context=context, question=question)
                if suggestion:
                    answer = answer + "\n\n" + suggestion

            return {
                "type": "answer",
                "content": answer,
                "query": str(atom),
                "results": results
            }

        except Exception as e:
            logger.error(f"QA Agent 처리 실패: {str(e)}")
            # 예외 발생 시에도 LLM 직접 답변 시도
            try:
                return self._llm_direct_answer(question, context)
            except Exception:
                return {"type": "error", "message": f"질문 처리 중 오류가 발생했습니다: {str(e)}"}

class DesireClassifier:
    """고객 Goal 분석 및 분류 - 욕구 분석"""
    
    def __init__(self):
        self.state_manager = StateManager()
        self.goal_manager = GoalManager()
        self.curriculum = Curriculum()
        self.progress_tracker = ProgressTracker(self.state_manager)
    
    def process(self, desire: str) -> Dict[str, Any]:
        """욕구를 분석하고 목표를 설정합니다"""
        logger.info(f"Desire Classifier 처리: {desire}")
        
        try:
            # 욕구 분석 및 목표 설정
            goal = f"{desire}에 대한 학습 목표"
            self.curriculum.add("short_term", goal)
            self.goal_manager.add(goal, priority=2)
            
            # 진행 상황 업데이트
            self.progress_tracker.set_progress(goal, "in_progress")
            
            return {
                "type": "desire",
                "goal": goal,
                "goals": self.goal_manager.show(),
                "curriculum": self.curriculum.show()
            }
            
        except Exception as e:
            logger.error(f"Desire Classifier 처리 실패: {str(e)}")
            return {"type": "error", "message": f"욕구 분석 중 오류가 발생했습니다: {str(e)}"}

class TaskManager:
    """고객 Goal 분석 및 분류 - 작업 관리"""
    
    def __init__(self):
        self.planner = Planner()
        self.executor = Executor()
        self.feedback = FeedbackAgent()
    
    def process(self, task: str) -> Dict[str, Any]:
        """작업을 관리하고 실행합니다"""
        logger.info(f"Task Manager 처리: {task}")
        
        try:
            # 작업 계획 수립
            plan = self.planner.make_plan(task)
            logger.info(f"작업 계획 수립: {len(plan)}개 단계")
            
            # 계획 실행
            exec_results = self.executor.execute(plan)
            logger.info(f"작업 실행 완료: {len(exec_results)}개 결과")
            
            # 피드백 생성
            feedback_result = self.feedback.evaluate(exec_results)
            logger.info("피드백 생성 완료")
            
            return {
                "type": "task",
                "task": task,
                "plan": plan,
                "execution": exec_results,
                "feedback": feedback_result
            }
            
        except Exception as e:
            logger.error(f"Task Manager 처리 실패: {str(e)}")
            return {"type": "error", "message": f"작업 처리 중 오류가 발생했습니다: {str(e)}"}

class BeliefManager:
    """Belief 조회 및 업데이트 - 학습자 상태 추적"""

    def __init__(self):
        self.kb_engine = None
        self.state_manager = StateManager()
        # 주제별 질문 횟수 추적 (user_id → {topic: count})
        self._topic_counts: Dict[str, Dict[str, int]] = {}
        self._init_kb()

    def _init_kb(self):
        """지식베이스 초기화 - 이미 로드된 NEO 엔진 공유 우선"""
        try:
            try:
                from .chat_ui import neo_kb_loader
                if neo_kb_loader:
                    self.kb_engine = neo_kb_loader.get_engine()
                    logger.info("Belief Manager: 공유된 NEO 엔진 사용")
                    return
            except Exception:
                pass
            self.kb_engine = build_kb()
            logger.info("Belief Manager 지식베이스 초기화 완료")
        except Exception as e:
            logger.error(f"Belief Manager 지식베이스 초기화 실패: {str(e)}")
            self.kb_engine = None

    def query(self, query) -> List[Dict[str, Any]]:
        """KB에서 쿼리를 실행합니다"""
        if not self.kb_engine:
            logger.error("지식베이스가 초기화되지 않았습니다.")
            return []

        try:
            results = self.kb_engine.query(query)
            logger.info(f"Belief Manager 쿼리 실행: {len(results)}개 결과")
            return results
        except Exception as e:
            logger.error(f"Belief Manager 쿼리 실행 실패: {str(e)}")
            return []

    def _extract_topic(self, text: str) -> str:
        """텍스트에서 핵심 주제 키워드 추출"""
        topic_keywords = [
            "흥선대원군", "병인양요", "신미양요", "강화도 조약", "갑신정변",
            "동학농민운동", "을미사변", "아관파천", "을사조약", "한일합방",
            "3.1운동", "임진왜란", "병자호란", "세종", "이순신", "안중근",
            "독립운동", "고려", "조선", "대한제국", "삼국", "통일신라",
            "고구려", "백제", "신라", "갑오개혁", "개화", "쇄국"
        ]
        for kw in topic_keywords:
            if kw in text:
                return kw
        # 키워드 없으면 첫 10자를 주제로
        return text[:10].strip()

    def update(self, new_info: str, user_id: str = "default"):
        """새로운 정보로 상태를 업데이트하고 주제 횟수를 추적합니다"""
        try:
            self.state_manager.set_last_topic(new_info)
            # 주제 추출 및 카운트 증가
            topic = self._extract_topic(new_info)
            if user_id not in self._topic_counts:
                self._topic_counts[user_id] = {}
            self._topic_counts[user_id][topic] = self._topic_counts[user_id].get(topic, 0) + 1
            logger.info(f"Belief Manager 상태 업데이트: {new_info} (주제: {topic}, 횟수: {self._topic_counts[user_id][topic]})")
        except Exception as e:
            logger.error(f"Belief Manager 상태 업데이트 실패: {str(e)}")

    def get_learning_context(self, user_id: str = "default") -> Dict[str, Any]:
        """학습 맥락 정보 반환 - DB 기반 단원 진행도 포함"""
        counts = self._topic_counts.get(user_id, {})
        last_topic = self.state_manager.get_last_topic() if hasattr(self.state_manager, 'get_last_topic') else None
        repeated_topics = {t: c for t, c in counts.items() if c >= 2}

        # DB에서 단원별 진행도 로드 (로그인 사용자만)
        weak_units = []
        next_recommended = None
        if "@" in user_id and user_id != "default":
            try:
                from .chat_ui import get_unit_progress_summary
                summary = get_unit_progress_summary(user_id)
                raw_weak = summary.get("weak_units", [])
                # weak_units는 dict 목록이므로 unit_id 문자열 목록으로 변환
                weak_units = [
                    u["unit_id"] if isinstance(u, dict) else u
                    for u in raw_weak
                ]
                next_recommended = summary.get("next_recommended")
            except Exception as e:
                logger.warning(f"단원 진행도 로드 실패: {str(e)}")

        depth_hint = "advanced" if repeated_topics or weak_units else "basic"

        return {
            "last_topic": last_topic,
            "topic_counts": counts,
            "repeated_topics": repeated_topics,
            "depth_hint": depth_hint,
            "weak_units": weak_units,             # 취약 단원 목록 (예: ["3", "5"])
            "next_recommended": next_recommended, # 다음 추천 단원 ID
        }

class OutputRefiner:
    """출력 텍스트 정제"""
    
    def refine(self, output: Dict[str, Any]) -> str:
        """처리 결과를 자연스러운 텍스트로 정제합니다"""
        logger.info(f"Output Refiner 처리: {output.get('type', 'unknown')}")
        
        if output["type"] == "answer":
            return output["content"]
        
        elif output["type"] == "desire":
            goal = output.get("goal", "목표")
            return f"학습 목표가 설정되었습니다: {goal}"
        
        elif output["type"] == "task":
            task = output.get("task", "작업")
            feedback = output.get("feedback", "완료")
            return f"작업 '{task}'이 완료되었습니다. 피드백: {feedback}"
        
        elif output["type"] == "error":
            return f"오류가 발생했습니다: {output.get('message', '알 수 없는 오류')}"
        
        elif output["type"] == "quiz":
            return output.get("content", "문제를 생성하지 못했습니다.")
        
        elif output["type"] == "static_text":
            return output.get("content", "")
        
        elif output["type"] == "function_result":
            return output.get("content", "함수 결과가 없습니다.")
        
        elif output["type"] == "incorrect":
            return output.get("message", "질문을 이해하지 못했습니다. 더 구체적으로 다시 입력해 주세요.")
        
        else:
            return f"처리 결과: {str(output)}"

class FunctionCaller:
    """지정된 함수 호출"""
    
    def __init__(self):
        pass
    
    def call(self, refined_input: str) -> Dict[str, Any]:
        try:
            if "시간" in refined_input or "현재시각" in refined_input:
                import datetime
                now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                return {"type": "function_result", "name": "current_time", "content": f"현재 시각은 {now} 입니다."}
            if "서버상태" in refined_input:
                return {"type": "function_result", "name": "server_status", "content": "서버는 정상 동작 중입니다."}
            return {"type": "function_result", "name": "noop", "content": "호출할 함수가 없습니다."}
        except Exception as e:
            return {"type": "error", "message": f"함수 호출 실패: {str(e)}"}

class StaticTextResponder:
    """지정된 텍스트 출력"""
    
    def __init__(self):
        self.snippets = {
            "도움말": "질문을 입력하면 한국사 지식베이스와 LLM을 통해 답변합니다. '문제 내줘', '요약', '비교', '원인', '과정' 등도 가능합니다.",
            "사용법": "예시) '이순신은 누구야', '임진왜란 원인 알려줘', '세종과 태종 비교', '세종대왕 요약'",
            "help": "Available intents: question, quiz, summarize, compare, why, how, who, when, function, static_text"
        }
    
    def respond(self, refined_input: str) -> Dict[str, Any]:
        for key, txt in self.snippets.items():
            if key in refined_input:
                return {"type": "static_text", "content": txt}
        return {"type": "static_text", "content": self.snippets["도움말"]}

class QuizGenerator:
    """LLM 기반 퀴즈 생성기 (동적으로 객관식 퀴즈 생성)"""
    
    def __init__(self, qa_agent: QAAgent):
        self.qa_agent = qa_agent
        self.known_entities = [
            "이순신", "세종", "세종대왕", "임진왜란", "이성계", "정도전",
            "김구", "안중근", "윤봉길", "동학농민운동", "3.1운동", "광복절"
        ]
        from .kqml2nl import get_connector
        self.llm = get_connector()
    
    def _to_info_prompt(self, refined_input: str) -> str:
        # "문제", "퀴즈", "내줘" 등을 정보 요청 형태로 치환
        tmp = refined_input
        # 먼저 "알려줘"가 이미 있는지 확인
        if "알려줘" in tmp:
            # 이미 "알려줘"가 있으면 그대로 사용
            return tmp
        # "알려줘"가 없으면 치환
        for k in ["문제", "퀴즈", "문항", "내줘", "내 줘", "출제", "내려줘"]:
            tmp = tmp.replace(k, "알려줘")
        # 중복 표현 정리
        while "알려줘알려줘" in tmp:
            tmp = tmp.replace("알려줘알려줘", "알려줘")
        tmp = tmp.replace("알려줘를 알려줘", "알려줘")
        tmp = tmp.replace("알려줘 를 알려줘", "알려줘")
        return tmp
    
    def _generate_quiz_with_llm(self, topic: str, context_info: str, quiz_type: str = "objective") -> Dict[str, Any]:
        """LLM을 사용하여 동적으로 퀴즈 생성 (객관식 또는 주관식)"""
        try:
            if quiz_type == "subjective":
                # 주관식 문제 생성
                system_prompt = """당신은 한국사 교육 전문가입니다. 주어진 주제에 대해 고등학교 수준의 주관식 퀴즈를 생성해주세요.

퀴즈 생성 규칙:
1. 문제는 명확하고 구체적으로 작성
2. 학생이 직접 답을 작성할 수 있는 형태로 구성
3. 정답은 정확한 역사적 사실에 기반
4. 모범 답안은 간결하고 명확하게 작성
5. 한국어로 작성
6. 이미 나온 문제와 중복되지 않도록 새로운 관점이나 다른 세부사항으로 문제를 만들어주세요
7. 같은 주제라도 다른 측면(시기, 인물, 사건의 다른 부분 등)을 다루어 다양성을 확보해주세요

출력 형식:
문제: [질문 내용]
모범답안: [정답 및 설명]"""
            else:
                # 객관식 문제 생성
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

            # 히스토리 정보 추출
            history_info = ""
            if "이미 나온 문제들:" in topic:
                history_info = f"\n\n중요: 다음 문제들은 이미 출제되었으므로 중복되지 않도록 다른 관점으로 문제를 만들어주세요:\n{topic.split('이미 나온 문제들:')[1].split(')')[0]}"
                topic = topic.split(' (이미 나온 문제들:')[0]  # 히스토리 정보 제거
            
            quiz_type_kr = "주관식" if quiz_type == "subjective" else "객관식"
            user_prompt = f"""주제: {topic}

관련 정보:
{context_info}{history_info}

위 정보를 바탕으로 {quiz_type_kr} 퀴즈를 생성해주세요."""

            response = self.llm.ask(user_prompt, system_prompt)
            
            # 응답 파싱
            lines = response.strip().split('\n')
            question = ""
            options = []
            answer = ""
            
            for line in lines:
                line = line.strip()
                if line.startswith('문제:'):
                    question = line.replace('문제:', '').strip()
                elif quiz_type == "objective" and (line.startswith('①') or line.startswith('②') or line.startswith('③') or line.startswith('④') or line.startswith('⑤')):
                    options.append(line)
                elif line.startswith('정답:') or line.startswith('모범답안:'):
                    answer = line.replace('정답:', '').replace('모범답안:', '').strip()
            
            if question and answer:
                result = {
                    "success": True,
                    "question": question,
                    "answer": answer,
                    "quiz_type": quiz_type
                }
                if quiz_type == "objective" and options:
                    result["options"] = options
                elif quiz_type == "objective":
                    return {"success": False, "error": "객관식 선택지 파싱 실패"}
                return result
            else:
                return {"success": False, "error": "퀴즈 파싱 실패"}
                
        except Exception as e:
            logger.error(f"LLM 퀴즈 생성 실패: {str(e)}")
            return {"success": False, "error": str(e)}

    def process(self, refined_input: str, context: Optional[str] = None) -> Dict[str, Any]:
        try:
            # 컨텍스트에서 핵심 엔티티 추출
            focus = None
            if context:
                for ent in self.known_entities:
                    if ent in context:
                        focus = ent
                        break
            
            info_prompt = self._to_info_prompt(refined_input)
            # 엔티티가 있으면 정보 요청을 해당 엔티티로 보정
            if focus and focus not in info_prompt:
                info_prompt = f"{focus}에 대해 알려줘"
            
            # 관련 정보 수집
            qa = self.qa_agent.process(info_prompt, context=context)
            context_info = ""
            if qa.get("type") == "answer" and qa.get("content"):
                context_info = qa["content"].strip()
            
            # 주제 결정
            if focus:
                topic = focus
            elif "이순신" in refined_input:
                topic = "이순신"
            elif "세종" in refined_input or "세종대왕" in refined_input:
                topic = "세종대왕"
            elif "임진왜란" in refined_input:
                topic = "임진왜란"
            else:
                topic = refined_input.replace("문제", "").replace("퀴즈", "").replace("내줘", "").strip()
            
            # 퀴즈 타입 결정 (주관식 키워드가 있으면 주관식, 아니면 랜덤 또는 객관식)
            import random
            quiz_type = "objective"  # 기본값은 객관식
            if any(kw in refined_input.lower() for kw in ["주관식", "서술형", "서술", "작성"]):
                quiz_type = "subjective"
            elif any(kw in refined_input.lower() for kw in ["객관식", "선택형"]):
                quiz_type = "objective"
            else:
                # 랜덤하게 선택 (50% 확률로 주관식)
                quiz_type = random.choice(["objective", "subjective"])
            
            # LLM으로 퀴즈 생성
            quiz_result = self._generate_quiz_with_llm(topic, context_info, quiz_type=quiz_type)
            
            if quiz_result.get("success"):
                # 퀴즈 내용을 문자열로 포맷팅
                content = f"문제: {quiz_result['question']}\n"
                if quiz_type == "objective" and quiz_result.get('options'):
                    for option in quiz_result['options']:
                        content += f"{option}\n"
                    content += f"정답: {quiz_result['answer']}"
                else:
                    content += f"모범답안: {quiz_result['answer']}"
                
                # quiz_data에 reference 정보 추가 (채점 시 사용)
                quiz_result["reference"] = context_info  # 문제 생성 시 사용된 참고 자료
                
                return {
                    "type": "quiz", 
                    "content": content,
                    "quiz_data": quiz_result  # 구조화된 데이터도 함께 반환 (reference 포함)
                }
            else:
                # 폴백: 기본 퀴즈 생성
                fallback_q = f"다음 질문에 답하세요: {info_prompt}"
                return {"type": "quiz", "content": f"문제: {fallback_q}\n정답(모범답안): 관련 정보를 찾지 못했습니다."}
                
        except Exception as e:
            logger.error(f"퀴즈 생성 중 오류: {str(e)}")
            return {"type": "error", "message": f"퀴즈 생성 중 오류: {str(e)}"}

class MapGenerator:
    """지도 HTML 생성기 - 한국사 관련 장소를 지도에 표시"""
    
    def __init__(self):
        # 한국사 주요 장소 좌표 (위도, 경도)
        self.location_coords = {
            "강화도": (37.7125, 126.4858),
            "서울": (37.5665, 126.9780),
            "경복궁": (37.5796, 126.9770),
            "경주": (35.8562, 129.2247),
            "부산": (35.1796, 129.0756),
            "인천": (37.4563, 126.7052),
            "평양": (39.0392, 125.7625),
            "개성": (37.9708, 126.5614),
            "한양": (37.5665, 126.9780),
            "조선": (37.5665, 126.9780),
            "신라": (35.8562, 129.2247),
            "백제": (36.4556, 127.1247),
            "고구려": (39.0392, 125.7625),
        }
        from .kqml2nl import get_connector
        self.llm = get_connector()
    
    def _extract_location(self, question: str) -> Optional[str]:
        """질문에서 장소 추출"""
        question_lower = question.lower()
        
        # 직접적인 장소 키워드 매칭
        for location in self.location_coords.keys():
            if location in question:
                return location
        
        # LLM으로 장소 추출 시도
        try:
            system_prompt = """당신은 한국사 관련 질문에서 장소나 지역을 추출하는 전문가입니다.
질문에서 언급된 한국사 관련 장소나 지역을 추출해주세요.

예시:
- "강화도 조약 어디서 체결됐어?" → 강화도
- "임진왜란 어디서 일어났어?" → 조선, 부산
- "경복궁 위치 알려줘" → 경복궁

장소를 찾을 수 없으면 "없음"을 출력하세요."""
            
            user_prompt = f"다음 질문에서 한국사 관련 장소를 추출해주세요: {question}"
            response = self.llm.ask(user_prompt, system_prompt)
            location = response.strip()
            
            if location and location != "없음" and len(location) < 20:
                return location
        except Exception as e:
            logger.warning(f"LLM 장소 추출 실패: {str(e)}")
        
        return None
    
    def _generate_map_html(self, location: str, lat: float, lon: float, description: str = "") -> str:
        """지도 HTML 생성 (Kakao Map API 사용)"""
        map_html = f"""
        <div class="map-container" style="width: 100%; height: 400px; margin: 10px 0; border: 2px solid #e0e0e0; border-radius: 8px; overflow: hidden;">
            <div id="map-{location.replace(' ', '-')}" style="width: 100%; height: 100%;"></div>
        </div>
        <script>
            // Kakao Map API를 사용한 지도 표시
            if (typeof kakao !== 'undefined' && kakao.maps) {{
                var container = document.getElementById('map-{location.replace(' ', '-')}');
                var options = {{
                    center: new kakao.maps.LatLng({lat}, {lon}),
                    level: 3
                }};
                var map = new kakao.maps.Map(container, options);
                
                // 마커 추가
                var markerPosition = new kakao.maps.LatLng({lat}, {lon});
                var marker = new kakao.maps.Marker({{
                    position: markerPosition
                }});
                marker.setMap(map);
                
                // 인포윈도우 추가
                var infowindow = new kakao.maps.InfoWindow({{
                    content: '<div style="padding: 5px; font-size: 12px;"><b>{location}</b><br/>{description}</div>'
                }});
                infowindow.open(map, marker);
            }} else {{
                // Kakao Map API가 없으면 iframe으로 대체 (Google Maps)
                var container = document.getElementById('map-{location.replace(' ', '-')}');
                container.innerHTML = '<iframe width="100%" height="100%" frameborder="0" style="border:0" src="https://www.google.com/maps/embed/v1/place?key=YOUR_API_KEY&q={lat},{lon}&zoom=12" allowfullscreen></iframe>';
            }}
        </script>
        """
        return map_html
    
    def process(self, refined_input: str, context: Optional[str] = None) -> Dict[str, Any]:
        """지도 생성 처리"""
        try:
            logger.info(f"Map Generator 처리: {refined_input}")
            
            # 장소 추출
            location = self._extract_location(refined_input)
            
            if not location:
                # 장소를 찾을 수 없으면 기본 서울 지도
                location = "서울"
                lat, lon = self.location_coords.get("서울", (37.5665, 126.9780))
                description = "한국사 관련 장소를 찾을 수 없어 서울을 표시합니다."
            else:
                # 좌표 찾기
                if location in self.location_coords:
                    lat, lon = self.location_coords[location]
                    description = f"{location}의 위치를 표시합니다."
                else:
                    # 좌표가 없으면 기본 서울
                    lat, lon = self.location_coords.get("서울", (37.5665, 126.9780))
                    description = f"{location}의 정확한 좌표를 찾을 수 없어 서울을 표시합니다."
            
            # 지도 HTML 생성
            map_html = self._generate_map_html(location, lat, lon, description)
            
            return {
                "type": "map",
                "content": f"## {location} 위치 지도\n\n{description}\n\n{map_html}",
                "location": location,
                "coordinates": {"lat": lat, "lon": lon},
                "map_html": map_html
            }
            
        except Exception as e:
            logger.error(f"지도 생성 중 오류: {str(e)}")
            return {"type": "error", "message": f"지도 생성 중 오류가 발생했습니다: {str(e)}"}

class BDIFlowOrchestrator:
    """BDI 플로우 오케스트레이터"""
    
    def __init__(self):
        self.input_refiner = InputRefiner()
        self.coref_resolver = CoreferenceResolver()
        self.intention_classifier = IntentionClassifier()
        self.qa_agent = QAAgent()
        self.desire_classifier = DesireClassifier()
        self.task_manager = TaskManager()
        self.belief_manager = BeliefManager()
        self.output_refiner = OutputRefiner()
        self.function_caller = FunctionCaller()
        self.static_text = StaticTextResponder()
        self.quiz_generator = QuizGenerator(self.qa_agent)
        self.map_generator = MapGenerator()
    
    def process(self, user_input: str, user_id: str = "default",
                pdf_context: Optional[str] = None) -> Dict[str, Any]:
        """BDI 플로우 전체 처리.

        pdf_context: 튜터 사이드바에서 선택한 참조 PDF의 검색 결과. QA/퀴즈 생성의 근거로 주입한다.
        """
        logger.info(f"  [Orchestrator] BDI 플로우 시작: {user_input[:60]}"
                    + (" [PDF참조]" if pdf_context else ""))

        try:
            # 1. Input_Refiner: 입력 메시지 정제
            refined_input = self.input_refiner.refine(user_input)
            logger.info(f"  [1/6 InputRefiner] 정제 완료: {refined_input[:60]}")

            # 2. Intention_Classifier: 의도 분석
            intention = self.intention_classifier.classify(refined_input)
            logger.info(f"  [2/6 IntentionClassifier] 의도 분류: '{intention}'")

            # 3. Belief_Manager: Belief 조회 및 업데이트 (user_id 포함)
            self.belief_manager.update(refined_input, user_id=user_id)
            logger.info(f"  [3/6 BeliefManager] Belief 업데이트 완료 (user={user_id})")

            # 3.5 최근 대화 컨텍스트 확보 및 지시어 해소
            convo_context = None
            try:
                from .chat_ui import get_conversation_context
                convo_context = get_conversation_context(user_id)
            except Exception:
                convo_context = None
            resolved_input = self.coref_resolver.resolve(refined_input, convo_context)
            logger.info(f"  [3.5/6 CorefResolver] 지시어 해소: {resolved_input[:60]}")

            # 3.6 Belief 학습 컨텍스트 가져오기 → QA 답변 수준 + 학습 유도에 사용
            belief_ctx = self.belief_manager.get_learning_context(user_id)
            depth_hint = belief_ctx.get("depth_hint", "basic")
            repeated_topics = belief_ctx.get("repeated_topics", {})
            weak_units = belief_ctx.get("weak_units", [])
            next_recommended = belief_ctx.get("next_recommended")
            logger.info(f"  [3.6/6 BeliefCtx] depth={depth_hint} | weak_units={weak_units} | next={next_recommended}")

            # 대화 컨텍스트에 Belief 힌트 추가
            enriched_context = convo_context or ""
            hints = []
            if depth_hint == "advanced" and repeated_topics:
                topics_str = ", ".join(repeated_topics.keys())
                hints.append(f"학생이 '{topics_str}'에 대해 반복 질문 중 - 더 심화된 설명 제공")
            if weak_units:
                try:
                    from .chat_ui import UNIT_KEYWORDS
                    weak_names = [f"{uid}단원({UNIT_KEYWORDS.get(uid, {}).get('name', uid)})" for uid in weak_units[:3]]
                    hints.append(f"취약 단원: {', '.join(weak_names)} - 관련 내용이면 이 단원 복습을 권장")
                except Exception:
                    hints.append(f"취약 단원 ID: {', '.join(weak_units[:3])}")
            if next_recommended:
                try:
                    from .chat_ui import UNIT_KEYWORDS
                    rec_name = UNIT_KEYWORDS.get(next_recommended, {}).get("name", next_recommended)
                    hints.append(f"다음 추천 학습: {next_recommended}단원 '{rec_name}'")
                except Exception:
                    pass
            if hints:
                enriched_context = "[학습 상태 정보: " + " / ".join(hints) + "]\n" + enriched_context

            # 4. 의도에 따른 분기 처리
            logger.info(f"  [4/6 Router] 의도 '{intention}'에 따른 처리 시작")
            if intention == "incorrect":
                result = {"type": "incorrect", "message": "입력이 불명확합니다. 구체적으로 질문이나 요청을 다시 적어주세요."}
            elif intention == "question" or intention in ["who", "when", "why", "how", "compare", "summarize"]:
                logger.info(f"  [4/6 Router] → QAAgent 호출")
                result = self.qa_agent.process(resolved_input, context=enriched_context or None,
                                               pdf_context=pdf_context)
            elif intention == "desire":
                logger.info(f"  [4/6 Router] → DesireClassifier 호출")
                result = self.desire_classifier.process(resolved_input)
            elif intention == "task":
                logger.info(f"  [4/6 Router] → TaskManager 호출")
                result = self.task_manager.process(resolved_input)
            elif intention == "quiz":
                logger.info(f"  [4/6 Router] → QuizGenerator 호출")
                quiz_ctx = ((pdf_context + "\n\n") if pdf_context else "") + (enriched_context or "")
                result = self.quiz_generator.process(resolved_input, context=quiz_ctx or None)
            elif intention == "where":
                logger.info(f"  [4/6 Router] → MapGenerator 호출")
                result = self.map_generator.process(resolved_input, context=enriched_context or None)
            elif intention == "function":
                logger.info(f"  [4/6 Router] → FunctionCaller 호출")
                result = self.function_caller.call(resolved_input)
            elif intention == "static_text":
                logger.info(f"  [4/6 Router] → StaticText 응답")
                result = self.static_text.respond(resolved_input)
            else:
                logger.warning(f"  [4/6 Router] 알 수 없는 의도: '{intention}'")
                result = {"type": "error", "message": "의도를 파악할 수 없습니다."}
            logger.info(f"  [4/6 Router] 처리 완료 | result type={result.get('type')}")

            # 5. Output_Refiner: 출력 정제
            final_answer = self.output_refiner.refine(result)
            logger.info(f"  [5/6 OutputRefiner] 정제 완료 | answer_len={len(final_answer)}")

            # 6. 결과 반환
            logger.info(f"  [6/6 Done] BDI 플로우 완료 | intention={intention}")
            return {
                "success": True,
                "intention": intention,
                "refined_input": refined_input,
                "resolved_input": resolved_input,
                "result": result,
                "final_answer": final_answer,
                "user_id": user_id
            }

        except Exception as e:
            import traceback
            logger.error(f"  [Orchestrator ERROR] {type(e).__name__}: {e}")
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "error": f"시스템 오류가 발생했습니다: {str(e)}",
                "user_id": user_id
            }
