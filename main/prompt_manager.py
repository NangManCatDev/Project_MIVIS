"""
시스템 프롬프트 관리 모듈
"""
import sys
from pathlib import Path
from typing import List, Optional, Dict
import logging

logger = logging.getLogger(__name__)


class PromptManager:
    """시스템 프롬프트 관리자"""
    
    def __init__(self, prompt_dir: str = None):
        """
        Args:
            prompt_dir: 프롬프트 디렉토리 경로 (None이면 프로젝트 루트의 system_prompt 사용)
        """
        if prompt_dir is None:
            if getattr(sys, "frozen", False):
                # PyInstaller exe: exe 옆 system_prompt 우선, 없으면 번들 기본값 사용
                exe_dir = Path(sys.executable).parent
                candidate = exe_dir / "system_prompt"
                self.prompt_dir = candidate if candidate.exists() else Path(sys._MEIPASS) / "system_prompt"
            else:
                self.prompt_dir = Path(__file__).parent.parent / "system_prompt"
        else:
            self.prompt_dir = Path(prompt_dir)
        
        # 절대 경로로 변환
        self.prompt_dir = self.prompt_dir.resolve()
        self.prompt_dir.mkdir(exist_ok=True)
    
    def list_prompts(self) -> List[Dict[str, str]]:
        """사용 가능한 프롬프트 목록 반환"""
        prompts = []
        
        try:
            if not self.prompt_dir.exists():
                return prompts
            
            for file_path in self.prompt_dir.glob("*.txt"):
                name = file_path.stem  # 확장자 제외한 파일명
                prompts.append({
                    "name": name,
                    "file": str(file_path),
                    "display_name": name.replace("_", " ").title()
                })
            
            # 이름순 정렬
            prompts.sort(key=lambda x: x["name"])
        except Exception as e:
            logger.error(f"프롬프트 목록 읽기 실패: {e}")
        
        return prompts
    
    def load_prompt(self, prompt_name: str) -> Optional[str]:
        """프롬프트 파일 로드"""
        try:
            prompt_file = self.prompt_dir / f"{prompt_name}.txt"
            
            if not prompt_file.exists():
                logger.warning(f"프롬프트 파일을 찾을 수 없습니다: {prompt_file}")
                return None
            
            with open(prompt_file, 'r', encoding='utf-8') as f:
                content = f.read().strip()
            
            return content
        except Exception as e:
            logger.error(f"프롬프트 로드 실패: {e}")
            return None
    
    def get_default_prompt(self) -> str:
        """기본 프롬프트 반환"""
        default_file = self.prompt_dir / "default.txt"
        
        if default_file.exists():
            content = self.load_prompt("default")
            if content:
                return content
        
        # 기본 프롬프트가 없으면 기본값 반환
        return """당신은 JARVIS입니다. 아이언맨의 AI 어시스턴트처럼 행동하세요.
친절하고 전문적이며, 때로는 유머러스하게 대답하세요.
한국어로 대화하세요."""
    
    def load_bdi_template(self) -> Optional[str]:
        """
        BDI 템플릿 파일 로드
        
        Returns:
            BDI 템플릿 내용, 파일이 없으면 None
        """
        try:
            bdi_template_file = self.prompt_dir / "bdi_template.txt"
            
            if not bdi_template_file.exists():
                logger.warning(f"BDI 템플릿 파일을 찾을 수 없습니다: {bdi_template_file}")
                return None
            
            with open(bdi_template_file, 'r', encoding='utf-8') as f:
                content = f.read().strip()
            
            return content
        except Exception as e:
            logger.error(f"BDI 템플릿 로드 실패: {e}")
            return None
    
    def wrap_with_bdi(self, base_prompt: str, bdi_config: Optional[Dict] = None) -> str:
        """
        기존 프롬프트를 BDI 구조로 래핑
        
        Args:
            base_prompt: 원본 프롬프트 내용
            bdi_config: BDI 설정 (선택적, 현재는 사용하지 않음)
        
        Returns:
            BDI 구조로 래핑된 프롬프트
        """
        # BDI 템플릿 파일에서 로드
        bdi_template = self.load_bdi_template()
        
        # 파일이 없으면 기본 템플릿 사용 (fallback)
        if not bdi_template:
            logger.warning("BDI 템플릿 파일을 찾을 수 없어 기본 템플릿을 사용합니다.")
            bdi_template = """[BDI Model - Belief-Desire-Intention]

[Belief - Current Understanding]
You understand the current conversation context. You have grasped the user's questions and requests.
At each response point, you recognize the current situation based on the conversation history.

[Desire - Goals and Wants]
- You want to help the user
- You want to provide accurate and useful information
- You want to maintain a natural and helpful conversation flow

[Intention - Planned Actions]
In each response, you will:
- Respond appropriately to the user's questions/requests
- Explicitly express Belief-Desire-Intention when necessary (in complex situations or important decisions)
- Maintain natural and useful conversation
- Follow the behavioral guidelines specified in the original prompt

[Original Prompt Content]
{original_prompt}"""
        
        # 원본 프롬프트를 템플릿에 삽입
        try:
            wrapped_prompt = bdi_template.format(original_prompt=base_prompt)
        except KeyError:
            # {original_prompt} 플레이스홀더가 없으면 단순히 추가
            logger.warning("BDI 템플릿에 {original_prompt} 플레이스홀더가 없습니다. 템플릿 끝에 추가합니다.")
            wrapped_prompt = bdi_template + "\n\n" + base_prompt
        
        return wrapped_prompt
    
    def load_response_prompt(self, prompt_name: str) -> Optional[str]:
        """
        RESPONSE_PROMPT 로드 (사용자 질문 응답용)
        
        Args:
            prompt_name: 프롬프트 이름
        
        Returns:
            프롬프트 내용
        """
        # 먼저 _response.txt 파일 시도
        response_file = self.prompt_dir / f"{prompt_name}_response.txt"
        if response_file.exists():
            return self.load_prompt(f"{prompt_name}_response")
        
        # 없으면 기본 프롬프트 사용
        return self.load_prompt(prompt_name)
    
    def load_followup_prompt(self, prompt_name: str) -> Optional[str]:
        """
        FOLLOWUP_PROMPT 로드 (후속 질문 생성용)
        
        Args:
            prompt_name: 프롬프트 이름
        
        Returns:
            프롬프트 내용
        """
        # 먼저 _followup.txt 파일 시도
        followup_file = self.prompt_dir / f"{prompt_name}_followup.txt"
        if followup_file.exists():
            return self.load_prompt(f"{prompt_name}_followup")
        
        # 기본 FOLLOWUP_PROMPT 반환
        return """당신은 AI 비서입니다. 사용자의 질문에 대한 응답 후, 진행을 촉진하는 짧은 후속 메시지를 생성하세요.
한 문장, 최대 20자 이내로 작성하세요.
"대화 연장"이 아닌 "진행 촉진" 목적입니다.
질문보다는 제안 형태로 작성하세요."""
    
    def load_proactive_prompt(self, prompt_name: str) -> Optional[str]:
        """
        PROACTIVE_PROMPT 로드 (이벤트/제안 발화용)
        
        Args:
            prompt_name: 프롬프트 이름
        
        Returns:
            프롬프트 내용
        """
        # 먼저 _proactive.txt 파일 시도
        proactive_file = self.prompt_dir / f"{prompt_name}_proactive.txt"
        if proactive_file.exists():
            return self.load_prompt(f"{prompt_name}_proactive")
        
        # 기본 PROACTIVE_PROMPT 반환
        return """당신은 AI 비서입니다. 이벤트 알림이나 제안을 간결하게 전달하세요.
비질문 기본, 1문장 가능, 간결하게 작성하세요."""




