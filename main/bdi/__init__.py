"""main/bdi — BDI 오케스트레이션 패키지 (설계서 §18).

지금까지 들어온 것:

    metrics.py  (Phase 0)  capability 예측 정확도 — §15.4
    model.py    (Phase 1)  Intention 데이터 구조와 상태 전이표 — §6
    store.py    (Phase 1)  영속 저장소 + 마이그레이션 + KV 미러 — §16

나머지(policy/registry/runner/tools/agents)는 해당 Phase 에서 추가한다 —
배관 없이 껍데기만 먼저 만들지 않는다.
"""
