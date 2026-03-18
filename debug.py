"""
디버그 인터페이스 - 독립 실행 프로그램
버그 발생 시 또는 상태 확인 시 사용

사용법:
    python debug.py
"""
from debug_interface import Application


def main():
    """디버그 인터페이스 메인 진입점"""
    app = None
    try:
        print("=" * 60)
        print("JARVIS 디버그 인터페이스 시작")
        print("=" * 60)
        print("이 도구는 버그 발생 시 또는 상태 확인용으로 사용됩니다.")
        print()
        
        app = Application()
        app.start()
    except KeyboardInterrupt:
        print("\n디버그 인터페이스가 사용자에 의해 중단되었습니다.")
    except Exception as e:
        print(f"\n오류 발생: {e}")
        print("자세한 내용은 app.log 파일을 확인하세요.")
        import traceback
        traceback.print_exc()
        # 에러 발생 시에도 잠시 대기하여 사용자가 에러 메시지를 볼 수 있도록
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






