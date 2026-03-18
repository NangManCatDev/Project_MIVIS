"""
MCU 제어 인터페이스 정의
"""
from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Any, Callable
from enum import Enum


class MCUStatus(Enum):
    """MCU 상태 열거형"""
    DISCONNECTED = "disconnected"
    CONNECTED = "connected"
    ERROR = "error"
    BUSY = "busy"


class MCUInterface(ABC):
    """MCU 기본 인터페이스 (블루투스 통신 기반)"""
    
    @abstractmethod
    def connect(self) -> bool:
        """블루투스를 통해 MCU(아두이노)에 연결"""
        pass
    
    @abstractmethod
    def disconnect(self) -> bool:
        """MCU 연결 해제"""
        pass
    
    @abstractmethod
    def send_command(self, command: str, *args, **kwargs) -> Optional[Any]:
        """블루투스를 통해 MCU에 명령 전송"""
        pass
    
    @abstractmethod
    def read_data(self) -> Optional[str]:
        """블루투스를 통해 MCU에서 데이터 읽기"""
        pass
    
    @abstractmethod
    def get_status(self) -> MCUStatus:
        """MCU 현재 상태 반환"""
        pass
    
    @abstractmethod
    def reset(self) -> bool:
        """MCU 리셋"""
        pass
    
    @abstractmethod
    def get_bluetooth_interface(self) -> Optional['BluetoothInterface']:
        """블루투스 통신 인터페이스 반환"""
        pass
    
    @abstractmethod
    def set_data_callback(self, callback: Callable[[str], None]) -> None:
        """수신된 데이터를 처리할 콜백 함수 설정"""
        pass


class BluetoothInterface(ABC):
    """블루투스 통신 인터페이스 (아두이노와 통신)"""
    
    @abstractmethod
    def scan_devices(self) -> List[Dict[str, Any]]:
        """사용 가능한 블루투스 장치 검색"""
        pass
    
    @abstractmethod
    def connect(self, address: str, port: int = 1) -> bool:
        """블루투스 장치에 연결"""
        pass
    
    @abstractmethod
    def disconnect(self) -> bool:
        """블루투스 연결 해제"""
        pass
    
    @abstractmethod
    def send_data(self, data: str) -> bool:
        """블루투스로 데이터 전송 (아두이노로 명령 전송)"""
        pass
    
    @abstractmethod
    def receive_data(self) -> Optional[str]:
        """블루투스에서 데이터 수신 (아두이노로부터 데이터 수신)"""
        pass
    
    @abstractmethod
    def is_connected(self) -> bool:
        """연결 상태 확인"""
        pass
    
    @abstractmethod
    def get_device_info(self) -> Optional[Dict[str, Any]]:
        """연결된 장치 정보 반환"""
        pass
    
    @abstractmethod
    def start_listening(self, callback: Callable[[str], None]) -> bool:
        """데이터 수신 리스너 시작 (콜백으로 데이터 전달)"""
        pass
    
    @abstractmethod
    def stop_listening(self) -> bool:
        """데이터 수신 리스너 중지"""
        pass


class GUIInterface(ABC):
    """GUI 인터페이스 (tkinter, PyQt 등 구현 가능)"""
    
    @abstractmethod
    def initialize(self) -> bool:
        """GUI 초기화"""
        pass
    
    @abstractmethod
    def create_main_window(self) -> bool:
        """메인 윈도우 생성"""
        pass
    
    @abstractmethod
    def update_mcu_status(self, mcu_id: str, status: MCUStatus) -> None:
        """MCU 상태 업데이트"""
        pass
    
    @abstractmethod
    def display_received_data(self, mcu_id: str, data: str) -> None:
        """블루투스로 수신된 데이터를 인터페이스에 표시"""
        pass
    
    @abstractmethod
    def display_sent_command(self, mcu_id: str, command: str) -> None:
        """전송한 명령을 인터페이스에 표시"""
        pass
    
    @abstractmethod
    def show_bluetooth_devices(self, devices: List[Dict[str, Any]]) -> None:
        """검색된 블루투스 장치 목록 표시"""
        pass
    
    @abstractmethod
    def show_message(self, message: str, msg_type: str = "info") -> None:
        """메시지 표시"""
        pass
    
    @abstractmethod
    def register_callback(self, event: str, callback: Callable) -> None:
        """이벤트 콜백 등록"""
        pass
    
    @abstractmethod
    def run(self) -> None:
        """GUI 실행"""
        pass
    
    @abstractmethod
    def close(self) -> None:
        """GUI 종료"""
        pass


class MCUManager:
    """여러 MCU를 관리하는 매니저 클래스"""
    
    def __init__(self):
        self._mcus: Dict[str, MCUInterface] = {}
    
    def register_mcu(self, mcu_id: str, mcu: MCUInterface) -> bool:
        """MCU 등록"""
        if mcu_id in self._mcus:
            return False
        self._mcus[mcu_id] = mcu
        return True
    
    def unregister_mcu(self, mcu_id: str) -> bool:
        """MCU 등록 해제"""
        if mcu_id not in self._mcus:
            return False
        mcu = self._mcus.pop(mcu_id)
        mcu.disconnect()
        return True
    
    def get_mcu(self, mcu_id: str) -> Optional[MCUInterface]:
        """특정 MCU 가져오기"""
        return self._mcus.get(mcu_id)
    
    def get_all_mcus(self) -> Dict[str, MCUInterface]:
        """모든 MCU 반환"""
        return self._mcus.copy()
    
    def connect_all(self) -> Dict[str, bool]:
        """모든 MCU 연결"""
        results = {}
        for mcu_id, mcu in self._mcus.items():
            results[mcu_id] = mcu.connect()
        return results
    
    def disconnect_all(self) -> Dict[str, bool]:
        """모든 MCU 연결 해제"""
        results = {}
        for mcu_id, mcu in self._mcus.items():
            results[mcu_id] = mcu.disconnect()
        return results
    
    def send_to_mcu(self, mcu_id: str, command: str, *args, **kwargs) -> Optional[Any]:
        """특정 MCU에 명령 전송"""
        mcu = self.get_mcu(mcu_id)
        if mcu is None:
            return None
        return mcu.send_command(command, *args, **kwargs)
    
    def broadcast_command(self, command: str, *args, **kwargs) -> Dict[str, Optional[Any]]:
        """모든 MCU에 명령 브로드캐스트"""
        results = {}
        for mcu_id, mcu in self._mcus.items():
            results[mcu_id] = mcu.send_command(command, *args, **kwargs)
        return results
    
    def get_all_status(self) -> Dict[str, MCUStatus]:
        """모든 MCU 상태 반환"""
        return {mcu_id: mcu.get_status() for mcu_id, mcu in self._mcus.items()}
    
    def list_mcus(self) -> List[str]:
        """등록된 MCU ID 목록 반환"""
        return list(self._mcus.keys())
    
    def count(self) -> int:
        """등록된 MCU 개수 반환"""
        return len(self._mcus)
    
    def start_data_listening(self, mcu_id: str) -> bool:
        """특정 MCU의 데이터 수신 리스너 시작"""
        mcu = self.get_mcu(mcu_id)
        if mcu is None:
            return False
        bt_interface = mcu.get_bluetooth_interface()
        if bt_interface is None:
            return False
        
        def data_callback(data: str):
            mcu.set_data_callback(lambda d: None)  # 기존 콜백 유지
            # 추가 처리 가능
        
        return bt_interface.start_listening(data_callback)
    
    def stop_data_listening(self, mcu_id: str) -> bool:
        """특정 MCU의 데이터 수신 리스너 중지"""
        mcu = self.get_mcu(mcu_id)
        if mcu is None:
            return False
        bt_interface = mcu.get_bluetooth_interface()
        if bt_interface is None:
            return False
        return bt_interface.stop_listening()






