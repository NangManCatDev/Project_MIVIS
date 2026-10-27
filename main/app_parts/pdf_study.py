"""main/app_parts/pdf_study.py: PDF 학습 도구 브리지 — 열기·쪽·질문·퀴즈·번역·OCR.

MivisApp 이 상속한다(app.py). 메서드 이름·동작은 app.py 에 있을 때와 같다."""
import threading


class PdfStudyMixin:
    """PDF 학습 도구 브리지 — 열기·쪽·질문·퀴즈·번역·OCR."""

    # 파일 탐색기에서 PDF 를 열면 뷰어 옆 칼럼에 붙는 Q&A·퀴즈·번역·OCR.
    # ⚠ 이름은 webview_gui.JsApi · ws_gui._WS_RETURN · preload.js WS_RETURN_METHODS 와
    #   **한 글자도 다르면 안 된다.** 하나라도 빠지면 렌더러에서 조용히 'not allowed'.
    def _pdf_study(self):
        """엔진을 처음 쓸 때 만든다 — PDF 를 안 여는 실행에서는 존재하지도 않는다.

        config 를 **함수로** 넘긴다: 설정 탭에서 API 키를 바꾸면 self.config 가 통째로
        새 dict 로 갈리는데(_apply_settings), 값을 넘겨 두면 엔진이 옛 키를 붙들고 있다.
        """
        eng = getattr(self, "pdf_study", None)
        if eng is None:
            from ..features.pdf_study import PdfStudy
            eng = PdfStudy(lambda: self.config)
            self.pdf_study = eng
        return eng

    def _pdf_study_open(self, path: str = "") -> dict:
        try:
            return self._pdf_study().open_doc(path)
        except Exception as e:
            self.logger.error("_pdf_study_open 오류: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    def _pdf_study_page(self, doc_id: str = "", page: int = 1,
                        zoom: float = 1.5, dpr: float = 1.0) -> dict:
        try:
            return self._pdf_study().page(doc_id, page, zoom, dpr)
        except Exception as e:
            self.logger.error("_pdf_study_page 오류: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    def _pdf_study_ask(self, doc_id: str = "", question: str = "") -> dict:
        try:
            return self._pdf_study().ask(doc_id, question)
        except Exception as e:
            self.logger.error("_pdf_study_ask 오류: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    def _pdf_study_quiz(self, doc_id: str = "", num_questions: int = 5,
                        difficulty: str = "easy") -> dict:
        try:
            return self._pdf_study().quiz(doc_id, num_questions, difficulty)
        except Exception as e:
            self.logger.error("_pdf_study_quiz 오류: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    def _pdf_study_translate(self, doc_id: str = "", page: int = 1,
                             force: bool = False) -> dict:
        try:
            return self._pdf_study().translate(doc_id, page, "ko", bool(force))
        except Exception as e:
            self.logger.error("_pdf_study_translate 오류: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    def _pdf_study_ocr(self, doc_id: str = "") -> dict:
        """**즉시 반환한다.** 30페이지 전사는 몇 분이 걸려서 렌더러의 요청-응답 타임아웃
        (15초)을 넘긴다. 진행과 결말은 `pdfStudyOcr` 푸시로 흘려보낸다 —
        health_import_start 와 같은 방식이다."""
        try:
            eng = self._pdf_study()
        except Exception as e:
            self.logger.error("_pdf_study_ocr 오류: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

        def _push(payload: dict):
            try:
                self.gui.push_js("pdfStudyOcr", dict(payload, doc_id=doc_id))
            except Exception:
                pass

        def _run():
            res = eng.ocr(doc_id, on_progress=lambda done, total:
                          _push({"phase": "progress", "done": done, "total": total}))
            _push(dict(res, phase="done"))

        threading.Thread(target=_run, name="pdf-study-ocr", daemon=True).start()
        return {"ok": True, "started": True}
