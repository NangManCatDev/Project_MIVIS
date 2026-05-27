"""
LLM 클라이언트 모듈
다양한 LLM API와 통신
"""
import logging
from typing import Optional, Dict, Any, List, Callable
import json

logger = logging.getLogger(__name__)


class LLMClient:
    """LLM 클라이언트 기본 클래스"""
    
    def __init__(self, api_key: Optional[str] = None, model: str = "gpt-3.5-turbo"):
        self.api_key = api_key
        self.model = model
        self.conversation_history: List[Dict[str, str]] = []
        self.system_prompt = """당신은 JARVIS입니다. 아이언맨의 AI 어시스턴트처럼 행동하세요.
친절하고 전문적이며, 때로는 유머러스하게 대답하세요.
한국어로 대화하세요."""
        self.functions: Dict[str, Callable] = {}
        self.function_definitions: List[Dict[str, Any]] = []
    
    def initialize(self) -> bool:
        """LLM 클라이언트 초기화"""
        raise NotImplementedError("하위 클래스에서 구현해야 합니다.")
    
    def chat(self, message: str) -> Optional[str]:
        """LLM과 대화"""
        raise NotImplementedError("하위 클래스에서 구현해야 합니다.")
    
    def chat_stream(self, message: str, on_chunk: Optional[Callable[[str], None]] = None,
                    system_suffix: Optional[str] = None) -> Optional[str]:
        """스트리밍 모드로 LLM과 대화

        system_suffix: 이번 호출에 한해 시스템 프롬프트 뒤에 덧붙일 지시문
            (예: '일본어 발음' 모드의 한국어/일본어 동시 출력 형식). 저장된
            self.system_prompt 는 바꾸지 않는다.
        """
        raise NotImplementedError("하위 클래스에서 구현해야 합니다.")

    def _effective_system_prompt(self, system_suffix: Optional[str] = None) -> str:
        """이번 호출용 시스템 프롬프트 (기본 + 선택적 suffix)."""
        if system_suffix:
            return f"{self.system_prompt}{system_suffix}"
        return self.system_prompt
    
    def reset_conversation(self):
        """대화 기록 초기화"""
        self.conversation_history = []
    
    def add_system_message(self, message: str):
        """시스템 메시지 추가"""
        self.system_prompt = message
    
    def register_function(self, name: str, description: str, parameters: Dict[str, Any], 
                         func: Callable):
        """
        함수 등록 (Function Calling)
        
        Args:
            name: 함수 이름
            description: 함수 설명
            parameters: 함수 파라미터 스키마 (JSON Schema 형식)
            func: 실제 함수
        """
        self.functions[name] = func
        self.function_definitions.append({
            "name": name,
            "description": description,
            "parameters": parameters
        })
        logger.info(f"함수 등록: {name}")
    
    def _execute_function(self, function_name: str, arguments: Dict[str, Any]) -> str:
        """함수 실행"""
        if function_name not in self.functions:
            return f"함수 '{function_name}'를 찾을 수 없습니다."
        
        try:
            result = self.functions[function_name](**arguments)
            if isinstance(result, str):
                return result
            else:
                return json.dumps(result, ensure_ascii=False)
        except Exception as e:
            logger.error(f"함수 실행 오류 ({function_name}): {e}")
            return f"함수 실행 중 오류가 발생했습니다: {str(e)}"


class OpenAILLMClient(LLMClient):
    """OpenAI API 클라이언트"""
    
    def initialize(self) -> bool:
        """OpenAI 클라이언트 초기화"""
        try:
            from openai import OpenAI
            if not self.api_key:
                logger.error("OpenAI API 키가 설정되지 않았습니다.")
                return False
            
            self.client = OpenAI(api_key=self.api_key)
            logger.info("OpenAI 클라이언트 초기화 완료")
            return True
        except ImportError:
            logger.error("openai 라이브러리가 설치되지 않았습니다.")
            logger.error("pip install openai")
            return False
        except Exception as e:
            logger.error(f"OpenAI 클라이언트 초기화 실패: {e}")
            return False
    
    def chat(self, message: str) -> Optional[str]:
        """OpenAI와 대화"""
        try:
            # 대화 기록에 사용자 메시지 추가
            self.conversation_history.append({"role": "user", "content": message})
            
            # API 호출
            messages = [{"role": "system", "content": self.system_prompt}]
            messages.extend(self.conversation_history[-10:])  # 최근 10개만 사용
            
            # Function Calling 지원
            tools = None
            if self.function_definitions:
                tools = [{"type": "function", "function": func_def} 
                        for func_def in self.function_definitions]
            
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=0.7,
                max_tokens=500,
                tools=tools,
                tool_choice="auto" if tools else None
            )
            
            response_message = response.choices[0].message
            assistant_message = response_message.content
            
            # Function Calling 처리
            if response_message.tool_calls:
                messages.append(response_message)
                for tool_call in response_message.tool_calls:
                    function_name = tool_call.function.name
                    function_args = json.loads(tool_call.function.arguments)
                    function_result = self._execute_function(function_name, function_args)
                    
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "name": function_name,
                        "content": function_result
                    })
                
                # 함수 실행 결과를 포함하여 다시 호출
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    temperature=0.7,
                    max_tokens=500
                )
                assistant_message = response.choices[0].message.content
            
            self.conversation_history.append({"role": "assistant", "content": assistant_message})
            
            logger.info(f"LLM 응답: {assistant_message}")
            return assistant_message
            
        except Exception as e:
            logger.error(f"LLM 통신 오류: {e}")
            return None
    
    def chat_stream(self, message: str, on_chunk: Optional[Callable[[str], None]] = None,
                    system_suffix: Optional[str] = None) -> Optional[str]:
        """스트리밍 모드로 OpenAI와 대화"""
        try:
            # 대화 기록에 사용자 메시지 추가
            self.conversation_history.append({"role": "user", "content": message})

            # API 호출
            messages = [{"role": "system", "content": self._effective_system_prompt(system_suffix)}]
            messages.extend(self.conversation_history[-10:])  # 최근 10개만 사용
            
            # Function Calling 지원
            tools = None
            if self.function_definitions:
                tools = [{"type": "function", "function": func_def} 
                        for func_def in self.function_definitions]
            
            stream = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=0.7,
                max_tokens=500,
                stream=True,  # 스트리밍 활성화
                tools=tools,
                tool_choice="auto" if tools else None
            )
            
            full_response = ""
            tool_calls = []
            current_tool_call = None
            
            for chunk in stream:
                delta = chunk.choices[0].delta
                
                # 일반 텍스트 응답
                if delta.content:
                    content = delta.content
                    full_response += content
                    if on_chunk:
                        on_chunk(content)
                
                # Function Calling 처리
                if delta.tool_calls:
                    for tool_call_delta in delta.tool_calls:
                        if tool_call_delta.index is not None:
                            # 새 tool call 시작
                            if tool_call_delta.index >= len(tool_calls):
                                tool_calls.append({
                                    "id": tool_call_delta.id,
                                    "type": "function",
                                    "function": {"name": "", "arguments": ""}
                                })
                            
                            current_tool_call = tool_calls[tool_call_delta.index]
                            
                            if tool_call_delta.id:
                                current_tool_call["id"] = tool_call_delta.id
                            if tool_call_delta.function:
                                if tool_call_delta.function.name:
                                    current_tool_call["function"]["name"] = tool_call_delta.function.name
                                if tool_call_delta.function.arguments:
                                    current_tool_call["function"]["arguments"] += tool_call_delta.function.arguments
            
            # Function Calling이 있었으면 처리
            if tool_calls:
                messages.append({
                    "role": "assistant",
                    "content": full_response if full_response else None,
                    "tool_calls": tool_calls
                })
                
                # 함수 실행
                for tool_call in tool_calls:
                    function_name = tool_call["function"]["name"]
                    function_args = json.loads(tool_call["function"]["arguments"])
                    function_result = self._execute_function(function_name, function_args)
                    
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call["id"],
                        "name": function_name,
                        "content": function_result
                    })
                
                # 함수 실행 결과를 포함하여 다시 호출 (스트리밍)
                stream = self.client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    temperature=0.7,
                    max_tokens=500,
                    stream=True
                )
                
                full_response = ""
                for chunk in stream:
                    if chunk.choices[0].delta.content:
                        content = chunk.choices[0].delta.content
                        full_response += content
                        if on_chunk:
                            on_chunk(content)
            
            # 대화 기록에 추가
            self.conversation_history.append({"role": "assistant", "content": full_response})
            
            logger.info(f"LLM 스트리밍 응답 완료: {full_response[:50]}...")
            return full_response
            
        except Exception as e:
            logger.error(f"LLM 스트리밍 통신 오류: {e}")
            return None


class AnthropicLLMClient(LLMClient):
    """Anthropic (Claude) API 클라이언트"""
    
    def initialize(self) -> bool:
        """Anthropic 클라이언트 초기화"""
        try:
            import anthropic
            if not self.api_key:
                logger.error("Anthropic API 키가 설정되지 않았습니다.")
                return False
            
            self.client = anthropic.Anthropic(api_key=self.api_key)
            logger.info("Anthropic 클라이언트 초기화 완료")
            return True
        except ImportError:
            logger.error("anthropic 라이브러리가 설치되지 않았습니다.")
            logger.error("pip install anthropic")
            return False
        except Exception as e:
            logger.error(f"Anthropic 클라이언트 초기화 실패: {e}")
            return False
    
    def chat(self, message: str) -> Optional[str]:
        """Anthropic과 대화"""
        try:
            # 대화 기록에 사용자 메시지 추가
            self.conversation_history.append({"role": "user", "content": message})
            
            # 메시지 포맷 변환
            messages = []
            for msg in self.conversation_history[-10:]:  # 최근 10개만 사용
                messages.append({
                    "role": msg["role"],
                    "content": msg["content"]
                })
            
            # Function Calling 지원 (tools)
            tools = None
            if self.function_definitions:
                tools = []
                for func_def in self.function_definitions:
                    tools.append({
                        "name": func_def["name"],
                        "description": func_def["description"],
                        "input_schema": func_def["parameters"]
                    })
            
            response = self.client.messages.create(
                model=self.model if hasattr(self, 'model') else "claude-3-sonnet-20240229",
                max_tokens=500,
                system=self.system_prompt,
                messages=messages,
                tools=tools
            )
            
            # Function Calling 처리
            if response.stop_reason == "tool_use":
                # 도구 사용이 필요한 경우
                tool_uses = [block for block in response.content if block.type == "tool_use"]
                messages.append({
                    "role": "assistant",
                    "content": response.content
                })
                
                for tool_use in tool_uses:
                    function_name = tool_use.name
                    function_args = tool_use.input
                    function_result = self._execute_function(function_name, function_args)
                    
                    messages.append({
                        "role": "user",
                        "content": [{
                            "type": "tool_result",
                            "tool_use_id": tool_use.id,
                            "content": function_result
                        }]
                    })
                
                # 함수 실행 결과를 포함하여 다시 호출
                response = self.client.messages.create(
                    model=self.model if hasattr(self, 'model') else "claude-3-sonnet-20240229",
                    max_tokens=500,
                    system=self.system_prompt,
                    messages=messages,
                    tools=tools
                )
            
            assistant_message = response.content[0].text if response.content else ""
            self.conversation_history.append({"role": "assistant", "content": assistant_message})
            
            logger.info(f"LLM 응답: {assistant_message}")
            return assistant_message
            
        except Exception as e:
            logger.error(f"LLM 통신 오류: {e}")
            return None
    
    def chat_stream(self, message: str, on_chunk: Optional[Callable[[str], None]] = None,
                    system_suffix: Optional[str] = None) -> Optional[str]:
        """스트리밍 모드로 Anthropic과 대화"""
        try:
            effective_system = self._effective_system_prompt(system_suffix)
            # 대화 기록에 사용자 메시지 추가
            self.conversation_history.append({"role": "user", "content": message})
            
            # 메시지 포맷 변환
            messages = []
            for msg in self.conversation_history[-10:]:  # 최근 10개만 사용
                messages.append({
                    "role": msg["role"],
                    "content": msg["content"]
                })
            
            # Function Calling 지원 (tools)
            tools = None
            if self.function_definitions:
                tools = []
                for func_def in self.function_definitions:
                    tools.append({
                        "name": func_def["name"],
                        "description": func_def["description"],
                        "input_schema": func_def["parameters"]
                    })
            
            # Anthropic은 스트리밍 지원
            with self.client.messages.stream(
                model=self.model if hasattr(self, 'model') else "claude-3-sonnet-20240229",
                max_tokens=500,
                system=effective_system,
                messages=messages,
                tools=tools
            ) as stream:
                full_response = ""
                tool_uses = []
                current_tool_use = None
                
                for event in stream:
                    if event.type == "content_block_delta":
                        if event.delta.type == "text_delta":
                            text = event.delta.text
                            full_response += text
                            if on_chunk:
                                on_chunk(text)
                    elif event.type == "content_block_start":
                        if event.content_block.type == "tool_use":
                            current_tool_use = {
                                "id": event.content_block.id,
                                "name": event.content_block.name,
                                "input": {}
                            }
                            tool_uses.append(current_tool_use)
                    elif event.type == "content_block_delta":
                        if event.delta.type == "input_json_delta" and current_tool_use:
                            # JSON 입력 누적 (간단한 구현)
                            pass
                
                # Function Calling이 있었으면 처리
                if tool_uses:
                    messages.append({
                        "role": "assistant",
                        "content": [{"type": "text", "text": full_response}] if full_response else []
                    })
                    
                    for tool_use in tool_uses:
                        function_name = tool_use["name"]
                        function_args = tool_use.get("input", {})
                        function_result = self._execute_function(function_name, function_args)
                        
                        messages.append({
                            "role": "user",
                            "content": [{
                                "type": "tool_result",
                                "tool_use_id": tool_use["id"],
                                "content": function_result
                            }]
                        })
                    
                    # 함수 실행 결과를 포함하여 다시 호출 (스트리밍)
                    with self.client.messages.stream(
                        model=self.model if hasattr(self, 'model') else "claude-3-sonnet-20240229",
                        max_tokens=500,
                        system=effective_system,
                        messages=messages,
                        tools=tools
                    ) as stream2:
                        full_response = ""
                        for text in stream2.text_stream:
                            full_response += text
                            if on_chunk:
                                on_chunk(text)
            
            # 대화 기록에 추가
            self.conversation_history.append({"role": "assistant", "content": full_response})
            
            logger.info(f"LLM 스트리밍 응답 완료: {full_response[:50]}...")
            return full_response
            
        except Exception as e:
            logger.error(f"LLM 스트리밍 통신 오류: {e}")
            return None


def create_llm_client(provider: str = "openai", api_key: Optional[str] = None, 
                      model: Optional[str] = None) -> LLMClient:
    """LLM 클라이언트 생성 팩토리 함수"""
    if provider.lower() == "openai":
        client = OpenAILLMClient(api_key=api_key, model=model or "gpt-3.5-turbo")
    elif provider.lower() == "anthropic" or provider.lower() == "claude":
        client = AnthropicLLMClient(api_key=api_key, model=model or "claude-3-sonnet-20240229")
    else:
        raise ValueError(f"지원하지 않는 LLM 제공자: {provider}")
    
    return client

