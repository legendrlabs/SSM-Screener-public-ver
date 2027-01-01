# 공시 기준 현금 회수 경로 연구

네이버파이낸셜·두나무의 포괄적 주식교환 사례로 공시 정정 전후의 회수 조건을 재현한다. `ssm.deal_recovery_research.evaluate_recovery`는 출처가 붙은 정규화 입력 한 건의 거래 이력을 오프라인에서 평가한다. 실제 공시 정규화와 증거 확인은 입력 작성자가 수행한다.

| 근거 | 연구 결과 |
| --- | --- |
| 기존 계약과 두나무 439,252원 매수예정가격 | 계약 및 가격을 이력에 보존한다. 규제 요건과 행사 자격, 지급 조건이 확인되어야 현재 회수가와 가격 괴리를 표시한다. |
| 2026-12-30 공정위 결합 금지와 기존 조건 삭제 | `REGULATORY_BLOCKED` 및 `WITHDRAWN`을 표시하고 현재 회수가와 스프레드를 비운다. 계약 이력은 `SIGNED`로 유지한다. |
| 어느 한 회사의 청구액이 기존 1.2조 원 해제 기준에 도달 | `APPRAISAL_CAP_REACHED`로 보류한다. 각 회사 총액을 따로 비교한다. |
| 재협의 발표 후 개정 조건 공시 | 독립된 개정 버전의 승인 및 지급 조건, 해당 주주의 행사 자격을 확인한다. 확정 계약 해제가 확인되면 그 거래는 `EXCLUDED`로 기록한다. |

`published_at`에는 사건일이나 수집 시각 대신 근거가 공개된 시각을 시간대와 함께 적는다. 평가 시각보다 나중에 공개된 자료는 이력과 판정에서 제외한다. `terms_id`는 서명된 조건의 버전을 가리킨다. 기존 조건이 재인용되더라도 같은 ID를 사용한다. 확인된 규제 금지와 계약 해제는 해당 거래에 적용한다. 공식 해제 후 별도 새 계약을 추적할 때는 독립된 거래 이력으로 입력한다.

현재 조건 버전에 대해 `REGULATORY_CLEARED` 또는 출처가 명시된 `REGULATORY_NOT_REQUIRED` 사건을 입력한다. `REGULATORY_NOT_REQUIRED`는 해당 거래에 승인이 필요 없다는 근거를 확인한 경우에 사용한다. 이전 버전의 승인이나 승인 불필요 근거는 새 버전에 승계되지 않는다. 현재 버전의 근거가 없으면 `REGULATORY_APPROVAL_UNVERIFIED`로 보류하고 회수가와 스프레드를 비운다. 확인된 규제 금지는 `REGULATORY_BLOCKED`로 표시하며 승인 불필요 사건이 들어와도 금지 상태를 유지한다.

`eligibility_verified_for`에는 주주확정 기준일, 사전 반대 통지, 계속 보유 등 해당 주주의 행사 자격을 확인한 조건 버전만 지정한다. `payment_conditions_verified_for`에는 해당 버전의 행사 기간, 청구 한도, 인허가 등 지급 관련 조건을 확인한 버전만 지정한다. 선택 입력 `market_price`에는 평가 시각까지 관측한 동일 종목·통화의 가격을 넣는다. 연구 출력의 `safe_to_act`는 항상 `False`다.

회귀 테스트는 공개 사실을 정규화한 시나리오를 사용한다. 테스트 시각과 개정 회수가 125,400원은 합성 입력이다. 실제 2026-12-30 장외가격으로 정정 전에 회수할 수 있었던 수익률을 역산하는 비교는 범위에서 제외한다.

- [한국거래소 기존 주식교환 공시](https://kind.krx.co.kr/external/2026/10/07/000306/20260929000011/91766.htm)
- [공정거래위원회 심사 결과](https://www.korea.kr/briefing/policyBriefingView.do?newsId=156796088)
- [네이버 정정공시](https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261230800280)
- [두나무 매수예정가격 삭제 보도](https://www.businessplus.kr/news/articleView.html?idxno=122348)

재현 명령은 `python -m pytest -q tests/test_deal_recovery_research.py`다.
