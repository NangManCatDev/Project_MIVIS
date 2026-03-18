"""
설정 및 로깅 관리
"""
import json
import logging
from typing import Dict, Any, Optional
from pathlib import Path


class ConfigManager:
    """설정 파일 관리 클래스 (.exe에서 사용)"""
    
    def __init__(self, config_path: str = "config.json"):
        self.config_path = Path(config_path)
        self._config: Dict[str, Any] = {}
        self.load()
    
    def load(self) -> bool:
        """설정 파일 로드"""
        try:
            if self.config_path.exists():
                with open(self.config_path, 'r', encoding='utf-8') as f:
                    self._config = json.load(f)
                return True
            else:
                self._config = self._get_default_config()
                self.save()
                return True
        except Exception as e:
            logging.error(f"설정 파일 로드 실패: {e}")
            self._config = self._get_default_config()
            return False
    
    def save(self) -> bool:
        """설정 파일 저장"""
        try:
            with open(self.config_path, 'w', encoding='utf-8') as f:
                json.dump(self._config, f, indent=4, ensure_ascii=False)
            return True
        except Exception as e:
            logging.error(f"설정 파일 저장 실패: {e}")
            return False
    
    def get(self, key: str, default: Any = None) -> Any:
        """설정 값 가져오기"""
        return self._config.get(key, default)
    
    def set(self, key: str, value: Any) -> bool:
        """설정 값 설정"""
        self._config[key] = value
        return self.save()
    
    def _get_default_config(self) -> Dict[str, Any]:
        """기본 설정 반환"""
        return {
            "bluetooth": {
                "port": 1,
                "timeout": 5.0,
                "auto_connect": False,
                "auto_reconnect": True,
                "scan_timeout": 10.0
            },
            "mcu": {
                "max_retry": 3,
                "command_timeout": 5.0,
                "data_buffer_size": 1024
            },
            "ui": {
                "window_width": 1600,
                "window_height": 900,
                "theme": "default",
                "show_data_log": True,
                "max_log_lines": 2000
            },
            "logging": {
                "level": "INFO",
                "file": "app.log",
                "console": True
            }
        }


class LoggingManager:
    """로깅 관리 클래스 (.exe에서 사용)"""
    
    @staticmethod
    def setup_logging(config: Optional[ConfigManager] = None):
        """로깅 설정"""
        log_config = config.get("logging", {}) if config else {}
        level = getattr(logging, log_config.get("level", "INFO"), logging.INFO)
        log_file = log_config.get("file", "app.log")
        console_log = log_config.get("console", True)
        
        # 로거 설정
        logger = logging.getLogger()
        logger.setLevel(level)
        
        # 기존 핸들러 제거
        logger.handlers.clear()
        
        # 포맷 설정
        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        
        # 파일 핸들러
        file_handler = logging.FileHandler(log_file, encoding='utf-8')
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
        
        # 콘솔 핸들러
        if console_log:
            console_handler = logging.StreamHandler()
            console_handler.setLevel(level)
            console_handler.setFormatter(formatter)
            logger.addHandler(console_handler)






