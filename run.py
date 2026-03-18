"""
JARVIS 메인 프로그램
LLM 기반 대화형 음성 인터페이스

디버그 인터페이스가 필요한 경우:
    python debug.py
"""
import traceback
from main.app import JarvisApp


def main():
    """메인 프로그램 진입점"""
    app = None
    try:
        app = JarvisApp()
        app.start()
    except KeyboardInterrupt:
        print("\nJARVIS가 사용자에 의해 중단되었습니다.")
    except Exception as e:
        print(f"\n오류 발생: {e}")
        print("자세한 내용은 jarvis.log 파일을 확인하세요.")
        traceback.print_exc()
        try:
            input("\n계속하려면 Enter를 누르세요...")
        except (KeyboardInterrupt, EOFError):
            pass
    finally:
        if app:
            try:
                app.shutdown()
            except:
                pass


if __name__ == "__main__":
    main()
