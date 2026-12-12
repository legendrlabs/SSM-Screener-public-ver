# Spike Anatomy — SSM 검증 계층 (운영자 전용 연구 도구)

질문: "하루 +100% 이상 급등한 미국 종목에는 직전에 무엇이 있었고, SSM은 그것을 잡았는가?"

결과에서 출발해 원인을 역추적하고, SSM 판정 규칙의 성적표를 만든다. 스캔 엔진(`ssm/`)과 판정 규칙은 바꾸지 않는다. 결과는 연구용이며 `safe_to_act=false`로 고정한다.

## 실행

```bash
export MASSIVE_API_KEY=...        # Massive(구 Polygon) 무료 Stocks Basic 키
export SEC_USER_AGENT="Name email@example.com"
python -m research.anatomy collect --start 2024-12-02 --end 2026-12-11   # 약 520회 호출, 13초 간격(약 2시간)
python -m research.anatomy build --sec --sec-max-rows 600
```

- 무료 플랜 기준: 분당 5회, 과거 약 2년, 장 마감 데이터. 당일 데이터는 미 동부 자정 이후에 받을 수 있다.
- 수집은 이어받기가 된다. 이틀 이상 지난 날짜는 `data/anatomy/massive/grouped/`에 캐시하고, 다시 실행하면 빠진 날만 요청한다.
- `data/anatomy/`(원자료)는 git에서 제외된다. 커밋, Actions artifact, 공개 저장소 어디에도 올리지 않는다. 공급자 재배포 조건 때문이다. 출력 CSV도 기본값으로 가격 열을 지운다(`--include-prices`는 로컬 전용).
- 이 도구와 `docs/anatomy.md`, `tests/test_anatomy.py`는 운영자 전용이다. 릴리스 manifest에서 제외되며 일반 SSM 스킬 사용자에게 배포되지 않는다.

## 정의

| 항목 | 규칙 |
|---|---|
| 급등 이벤트 | 전 거래일 종가 대비 종가 또는 장중 고가가 2배 이상 (`close_spike` / `intraday_only` 구분) |
| 대상 | 대문자 1~5자 종목(5번째 글자 W/U/R/Z 제외), 전일 종가 ≥ $0.05, 전일 거래량 > 0, 직전 거래일 bar 필수 |
| 가격 | 미조정(raw) 가격으로 시점 그대로 사용. 액면분할 시행일은 해당 종목-일을 제외하고, 기간 수익률은 split_from/split_to 계수로 환산 |
| 클러스터 | 같은 종목이 5거래일 안에 다시 급등하면 독립 표본이 아니므로 통계는 `cluster_first`만 사용 |
| 대조군 | 같은 날 급등하지 않은 적격 종목에서 무작위 5개(시장 전체 기준선)와 가격·거래대금 구간을 맞춘 5개(소형주 내부 비교). 구간을 맞춘 변수는 설계상 lift≈1 |
| 특징(T-1까지) | price_lt_1, price_1_to_5, low_dollar_volume(<$250k), beaten_down_20d(≤-50%), run_up_20d(≥+50%), volume_surge_t1(≥3×직전 20개 유효 거래일 중앙값), prior_spike_250d(250거래일 전체 관측 없이는 미발생을 단정하지 않음), reverse_split_120d |
| SEC 특징(T-1 이전 제출분만) | dilution_supply_90d(S-1/S-3/F-1/F-3/424B), ownership_13d_90d, microcap_lt_50m(T-1 이전에 제출된 DEI 주식수 × T-1 종가) |
| 동시 재료(예측 변수 아님) | D[i-1]~D[i]의 8-K/6-K. SSM `classify_event`로 분류하고 proof ≥ 2이면 `ssm_material_event` |
| 사후 성과 | T+1/5/20 종가의 급등일 종가 대비 수익률, 급등 상승분 보존 비율(`gain_kept`). 거래가 없으면 None(정지·상폐) |

## 해석 주의

- 사례-대조 설계라서 lift는 "급등 종목에서 그 특징이 얼마나 더 흔했나"를 뜻한다. 급등할 확률 자체가 아니다.
- 표본 30개 미만이거나 결측이 20%를 넘으면 `DATA_HOLD`, 신뢰구간이 겹치면 `OVERLAPPING_CI`로 표시한다.
- 지금의 SEC 티커 맵에 없는 상장폐지·변경 종목은 `UNMAPPED`로 남긴다. 추정해서 채우지 않는다. 그래서 SEC 커버리지는 생존 종목 쪽으로 치우친다.
- 2년치 무료 데이터는 국면 하나를 크게 반영할 수 있다. 결론을 SSM 규칙으로 옮기기 전에 다른 기간으로 재검증한다.

## 다음 단계 (미구현)

1. SSM 출력 전진 원장: 매 정상 스캔의 PASS/WATCH를 일자별로 쌓아 두고, 이후 급등 이벤트와 대조해 적중률과 놓친 유형을 집계한다. Actions artifact는 7일 뒤 사라지므로 별도 저장 위치가 필요하다.
2. lift가 확인된 특징만 SSM 점수 또는 관찰 목록 규칙에 반영한다. 반영할 때마다 이 검증을 다시 실행한다.
