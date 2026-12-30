#!/usr/bin/env python3
"""
아토 브리핑 (ATO DAILY) 매일 자동 뉴스 수집 및 5단계 학습 콘텐츠 생성기
- 외부 라이브러리 설치 없이 Python 3 표준 라이브러리만 사용합니다.
- 무료 공개 RSS에서 최신 경제·정치 헤드라인의 팩트/날짜만 수집한 뒤,
  Gemini API(무료 티어)로 저작권에 안전한 교육용 브리핑·미션·퀴즈를 완전 재창작합니다.
- 결과는 저장소 루트의 today.json 파일로 저장되어 Vercel에 자동 배포됩니다.
"""

import datetime
import email.utils
import html
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

# 한국 표준시(KST = UTC+9)
KST = datetime.timezone(datetime.timedelta(hours=9))
WEEKDAYS_KO = ["월", "화", "수", "목", "금", "토", "일"]

# 수집할 무료 공개 RSS 피드 목록 (1순위: 구글 뉴스 한국어, 백업: 주요 언론 RSS)
RSS_FEEDS = {
    "economy": [
        "https://news.google.com/rss/search?q=%ED%95%9C%EA%B5%AD+%EA%B2%BD%EC%A0%9C+%EA%B8%88%EB%A6%AC+%ED%99%98%EC%9C%A8+%EB%B0%98%EB%8F%84%EC%B2%B4+%EC%A6%9D%EC%8B%9C+when:2d&hl=ko&gl=KR&ceid=KR:ko",
        "https://www.hankyung.com/feed/economy",
        "https://www.mk.co.kr/rss/30100041/",
        "https://www.yna.co.kr/rss/economy.xml",
    ],
    "politics": [
        "https://news.google.com/rss/search?q=%EA%B5%AD%ED%9A%8C+%EC%A0%95%EC%B1%85+%EC%98%88%EC%82%B0+%EC%99%B8%EA%B5%90+%ED%86%B5%EC%83%81+when:2d&hl=ko&gl=KR&ceid=KR:ko",
        "https://www.hankyung.com/feed/politics",
        "https://www.mk.co.kr/rss/30200030/",
        "https://www.yna.co.kr/rss/politics.xml",
    ],
}

# 사용할 Gemini 모델 (무료 티어 지원, 1순위 실패 시 2순위로 자동 전환)
GEMINI_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.0-flash",
]


def clean_html(raw: str) -> str:
    """RSS 제목·요약에 포함된 HTML 태그와 엔티티를 깔끔하게 제거합니다."""
    if not raw:
        return ""
    text = html.unescape(raw)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def parse_pub_date(raw_date: str, fallback_dt: datetime.datetime) -> datetime.datetime:
    """RSS pubDate 문자열을 KST datetime으로 변환합니다."""
    if not raw_date:
        return fallback_dt
    try:
        dt = email.utils.parsedate_to_datetime(raw_date)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(KST)
    except Exception:
        return fallback_dt


def fetch_rss_items(section: str, now_kst: datetime.datetime, max_items: int = 16) -> list:
    """지정된 섹션(economy 또는 politics)의 최신 RSS 기사 목록을 수집합니다."""
    collected = []
    seen_titles = set()
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; ATO-Daily-Bot/1.0)",
        "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    }

    for url in RSS_FEEDS[section]:
        if len(collected) >= max_items:
            break
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                xml_bytes = resp.read()
            root = ET.fromstring(xml_bytes)
            for item in root.findall(".//item"):
                title = clean_html(item.findtext("title", ""))
                source_name = clean_html(item.findtext("source", ""))
                if " - " in title and not source_name:
                    parts = title.rsplit(" - ", 1)
                    title, source_name = parts[0].strip(), parts[1].strip()
                if not title or len(title) < 8:
                    continue

                norm_key = re.sub(r"\W+", "", title)[:24]
                if norm_key in seen_titles:
                    continue
                seen_titles.add(norm_key)

                pub_dt = parse_pub_date(item.findtext("pubDate", ""), now_kst)
                desc = clean_html(item.findtext("description", ""))[:220]
                collected.append(
                    {
                        "title": title,
                        "date": pub_dt.strftime("%Y.%m.%d"),
                        "mmdd": pub_dt.strftime("%m.%d"),
                        "source": source_name or "주요 언론 종합",
                        "summary": desc,
                    }
                )
                if len(collected) >= max_items:
                    break
        except Exception as exc:
            print(f"[WARN] RSS 수집 실패 ({section} / {url}): {exc}", file=sys.stderr)

    return collected


def build_prompt(section: str, news_items: list, now_kst: datetime.datetime) -> str:
    """아토 브리핑 5단계 학습 규격(today.json)에 맞는 Gemini 프롬프트를 생성합니다."""
    today_str = now_kst.strftime("%Y.%m.%d")
    today_compact = now_kst.strftime("%Y%m%d")

    if section == "economy":
        section_ko = "경제면"
        categories = ["한국 거시경제", "국내 기업·산업·주식", "미국·글로벌·빅테크"]
        neutrality_note = "특정 종목 매수·매도를 권유하지 말고, 경제 원리와 산업 구조 이해 중심으로 작성하세요."
        stage_guide = (
            "- briefings[0] (CH.01 견습 배달원): 초보자도 이해하는 쉬운 생활 비유 중심 2문단.\n"
            "- briefings[1] (CH.02 수습 기자): 핵심 원인과 결과(지표 연결고리) 중심 2문단.\n"
            "- briefings[2] (CH.03 종합 데스크): 수혜·부담 업종과 시장 파급력 중심 2문단.\n"
            "- briefings[3] (CH.04 편집국장): 긍정 요인 뒤에 숨은 리스크 변수와 상충 요인 2문단.\n"
            "- briefings[4] (CH.05 미디어 발행인): 시장을 관통하는 거시 전략 프레임과 관전 지표 2문단."
        )
    else:
        section_ko = "정치면"
        categories = ["국회·입법", "정책·재정", "외교·통상"]
        neutrality_note = (
            "어느 특정 정당·진영에도 치우치지 않도록 철저히 기계적·구조적 중립을 지키세요. "
            "선정적 정쟁이나 인신공격 뉴스는 배제하고, 입법 절차·예산·정책·외교 통상처럼 시민 생활과 직결된 주제를 선정하세요."
        )
        stage_guide = (
            "- briefings[0] (CH.01 견습 배달원): 초보자도 이해하는 쉬운 제도·생활 설명 2문단.\n"
            "- briefings[1] (CH.02 수습 기자): 입법·정책·외교가 진행되는 절차와 흐름 중심 2문단.\n"
            "- briefings[2] (CH.03 종합 데스크): 찬반·양측 논리와 이해관계자별 입장 비교 2문단.\n"
            "- briefings[3] (CH.04 편집국장): 기대 효과와 함께 점검할 제도적 리스크 변수 2문단.\n"
            "- briefings[4] (CH.05 미디어 발행인): 시민·산업 관점의 균형 잡힌 1면 편집 전략 2문단."
        )

    headlines_block = "\n".join(
        f"{idx + 1}. [{it['date']}] {it['title']} (참고: {it['source']}) — {it['summary']}"
        for idx, it in enumerate(news_items)
    )

    return f"""
당신은 한국어 경제·정치 문해력 학습 앱 '아토 브리핑(ATO DAILY)'의 수석 에디터입니다.
아래 최신 뉴스 헤드라인 목록({today_str} KST 기준)에서 서로 주제가 겹치지 않는 핵심 이슈 3건을 골라,
{section_ko} 학습 기사 3편을 완전한 JSON 형식으로 창작하세요.

[저작권 및 편집 원칙]
1. 원문 문장을 그대로 복사하지 말고, 핵심 사건의 팩트와 날짜만 바탕으로 완전히 새로운 교육용 해설로 재창작하세요.
2. {neutrality_note}
3. 카테고리 3개는 순서대로 반드시 {json.dumps(categories, ensure_ascii=False)} 를 사용하세요.
4. 매우 중요(본문 하이라이트 규칙): 각 기사의 `terms` 배열에 들어가는 핵심 용어 3개의 `term` 문자열이, 해당 기사의 `briefings` 5개 문단(0~4번) **모두에 토씨 하나 다르지 않게 정확히 포함**되어야 합니다. 본문에 없는 단어는 절대 `terms`에 넣지 마세요.
5. `briefings` 단계별 톤 가이드:
{stage_guide}
6. 각 문단은 줄바꿈 문자 `\\n\\n`으로 2문단으로 나누고, 전체 길이는 180~260자 내외로 모바일에서 읽기 좋게 쓰세요.

[최신 수집 헤드라인]
{headlines_block}

[출력 JSON 스키마 - 반드시 이 구조 그대로 반환]
{{
  "articles": [
    {{
      "id": "{section}-1-{today_compact}",
      "section": "{section}",
      "category": "{categories[0]}",
      "sourceDate": "YYYY.MM.DD 자 기사",
      "sourceTag": "[MM.DD 자]",
      "sourceRef": "예: 금융시장·주요 경제매체 브리핑 재구성",
      "title": "32자 이내의 깔끔한 기사 제목",
      "shortTitle": "16자 이내의 짧은 미션 제목",
      "terms": [
        {{
          "term": "핵심용어1 (괄호 없는 간결한 표기 권장)",
          "aliases": [],
          "def": "초보자도 바로 이해하는 쉬운 한 문장 정의",
          "example": "기사 맥락 또는 일상과 연결된 구체적 예시 한 문장"
        }},
        {{ "term": "핵심용어2", "aliases": [], "def": "...", "example": "..." }},
        {{ "term": "핵심용어3", "aliases": [], "def": "...", "example": "..." }}
      ],
      "briefings": [
        "CH.01 본문 (핵심용어 1,2,3 모두 포함)",
        "CH.02 본문 (핵심용어 1,2,3 모두 포함)",
        "CH.03 본문 (핵심용어 1,2,3 모두 포함)",
        "CH.04 본문 (핵심용어 1,2,3 모두 포함)",
        "CH.05 본문 (핵심용어 1,2,3 모두 포함)"
      ],
      "missions": {{
        "0": {{
          "type": "match",
          "prompt": "기사 속 핵심 용어 3가지를 뜻과 연결해 보세요.",
          "pairs": [
            {{ "id": "m1", "left": "핵심용어1", "right": "핵심용어1의 짧은 뜻(28자 이내)" }},
            {{ "id": "m2", "left": "핵심용어2", "right": "핵심용어2의 짧은 뜻(28자 이내)" }},
            {{ "id": "m3", "left": "핵심용어3", "right": "핵심용어3의 짧은 뜻(28자 이내)" }}
          ]
        }},
        "1": {{
          "type": "chain",
          "prompt": "기사의 원인·절차가 결과로 이어지는 흐름을 순서대로 조립하세요. (함정 1개 포함)",
          "correct": ["1단계 문장", "2단계 문장", "3단계 문장"],
          "pool": ["2단계 문장", "엉뚱한 함정 문장 1개", "1단계 문장", "3단계 문장"]
        }},
        "2": {{
          "type": "sort",
          "prompt": "뉴스의 파급 효과 또는 양측 입장을 알맞게 분류하세요.",
          "labelA": "분류A 라벨 (예: 수혜 / 신속 처리)",
          "labelB": "분류B 라벨 (예: 부담 / 신중 보완)",
          "items": [
            {{ "title": "항목1", "sub": "짧은 설명", "ans": "A" }},
            {{ "title": "항목2", "sub": "짧은 설명", "ans": "B" }},
            {{ "title": "항목3", "sub": "짧은 설명", "ans": "A" }},
            {{ "title": "항목4", "sub": "짧은 설명", "ans": "B" }}
          ]
        }},
        "3": {{
          "type": "sort",
          "prompt": "편집국장 시각에서 기대 요인과 리스크 변수를 감별하세요.",
          "labelA": "기회 요인",
          "labelB": "리스크 변수",
          "items": [
            {{ "title": "항목1", "sub": "짧은 설명", "ans": "A" }},
            {{ "title": "항목2", "sub": "짧은 설명", "ans": "B" }},
            {{ "title": "항목3", "sub": "짧은 설명", "ans": "A" }},
            {{ "title": "항목4", "sub": "짧은 설명", "ans": "B" }}
          ]
        }},
        "4": {{
          "type": "strategy",
          "prompt": "독자에게 가장 균형 잡힌 통찰을 주는 1면 전략 헤드라인을 고르세요.",
          "options": [
            {{ "text": "극단적·편향적 오답 제목 1", "ok": false }},
            {{ "text": "핵심 맥락과 양면성을 균형 있게 담은 정답 제목", "ok": true }},
            {{ "text": "사실과 어긋난 오답 제목 2", "ok": false }}
          ],
          "reason": "정답 제목이 1면에 적합한 이유 한 문장"
        }}
      }},
      "quizzes": [
        {{ "q": "CH.01 이해도 질문", "opts": ["보기1", "보기2", "보기3"], "ans": 0, "exp": "해설" }},
        {{ "q": "CH.02 이해도 질문", "opts": ["보기1", "보기2", "보기3"], "ans": 1, "exp": "해설" }},
        {{ "q": "CH.03 이해도 질문", "opts": ["보기1", "보기2", "보기3"], "ans": 0, "exp": "해설" }},
        {{ "q": "CH.04 이해도 질문", "opts": ["보기1", "보기2", "보기3"], "ans": 2, "exp": "해설" }},
        {{ "q": "CH.05 이해도 질문", "opts": ["보기1", "보기2", "보기3"], "ans": 0, "exp": "해설" }}
      ]
    }}
  ]
}}
""".strip()


def call_gemini_json(prompt: str, api_key: str) -> dict:
    """Gemini REST API를 호출하고 JSON 응답을 파싱합니다."""
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.4,
            "responseMimeType": "application/json",
        },
    }
    data_bytes = json.dumps(payload).encode("utf-8")

    last_err = None
    for model in GEMINI_MODELS:
        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent?key={urllib.parse.quote(api_key)}"
        )
        for attempt in range(2):
            try:
                req = urllib.request.Request(
                    endpoint,
                    data=data_bytes,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=90) as resp:
                    res_json = json.loads(resp.read().decode("utf-8"))

                text = (
                    res_json["candidates"][0]["content"]["parts"][0]["text"].strip()
                )
                text = re.sub(r"^```(?:json)?\s*", "", text)
                text = re.sub(r"\s*```$", "", text)
                return json.loads(text)
            except Exception as exc:
                last_err = exc
                print(
                    f"[WARN] Gemini 호출 재시도 ({model}, 시도 {attempt + 1}): {exc}",
                    file=sys.stderr,
                )
                time.sleep(3)

    raise RuntimeError(f"Gemini API 호출에 최종 실패했습니다: {last_err}")


def validate_and_normalize_articles(
    articles: list, section: str, now_kst: datetime.datetime
) -> list:
    """생성된 기사 3편의 데이터 무결성을 검증하고 퍼즐/퀴즈 오류를 자동 보정합니다."""
    if not isinstance(articles, list) or len(articles) < 3:
        raise ValueError(
            f"{section} 기사 수가 3편 미만입니다: {len(articles) if isinstance(articles, list) else 'invalid'}"
        )

    today_compact = now_kst.strftime("%Y%m%d")
    today_dot = now_kst.strftime("%Y.%m.%d")
    today_mmdd = now_kst.strftime("%m.%d")
    normalized = []

    for idx, art in enumerate(articles[:3]):
        art["id"] = f"{section}-{idx + 1}-{today_compact}"
        art["section"] = section
        art.setdefault("sourceDate", f"{today_dot} 자 기사")
        art.setdefault("sourceTag", f"[{today_mmdd} 자]")
        art.setdefault("sourceRef", "주요 언론·공공 브리핑 재구성")

        # 1. terms & briefings 검증
        terms = art.get("terms", [])
        briefings = art.get("briefings", [])
        if len(terms) != 3 or len(briefings) != 5:
            raise ValueError(
                f"{art['id']}의 terms({len(terms)}) 또는 briefings({len(briefings)}) 개수가 올바르지 않습니다."
            )
        for t in terms:
            t.setdefault("aliases", [])

        # 2. missions (0~4) 검증 및 자동 보정
        missions = art.get("missions", {})
        for k in ("0", "1", "2", "3", "4"):
            if k not in missions:
                raise ValueError(f"{art['id']}에 mission '{k}'가 누락되었습니다.")

        # CH.01 match 미션 검증
        match_pairs = missions["0"].get("pairs", [])
        if len(match_pairs) != 3:
            raise ValueError(f"{art['id']} match.pairs가 3개가 아닙니다.")
        for p_idx, p in enumerate(match_pairs):
            p["id"] = f"{section[0]}{idx + 1}p{p_idx + 1}"

        # CH.02 chain 미션: pool에 correct 3개가 정확히 포함되도록 보장
        chain = missions["1"]
        correct_blocks = [str(x).strip() for x in chain.get("correct", [])[:3]]
        if len(correct_blocks) != 3:
            raise ValueError(f"{art['id']} chain.correct가 3개가 아닙니다.")
        traps = [
            str(x).strip()
            for x in chain.get("pool", [])
            if str(x).strip() not in correct_blocks
        ]
        trap = traps[0] if traps else "관련 시장과 제도가 하루 만에 전면 폐지됨"
        pool = correct_blocks + [trap]
        random.shuffle(pool)
        chain["correct"] = correct_blocks
        chain["pool"] = pool

        # CH.03, CH.04 sort 미션 검증
        for sk in ("2", "3"):
            s_items = missions[sk].get("items", [])
            if len(s_items) < 2:
                raise ValueError(f"{art['id']} sort({sk}) items가 부족합니다.")
            for it in s_items:
                if it.get("ans") not in ("A", "B"):
                    it["ans"] = "A"

        # CH.05 strategy 미션: options 섞기 및 정답 1개 검증
        strat = missions["4"]
        opts = strat.get("options", [])
        if len(opts) != 3 or sum(1 for o in opts if o.get("ok")) != 1:
            raise ValueError(f"{art['id']} strategy options가 올바르지 않습니다.")
        random.shuffle(opts)
        strat["options"] = opts

        # 3. quizzes (5개) 검증
        quizzes = art.get("quizzes", [])
        if len(quizzes) != 5:
            raise ValueError(f"{art['id']} quizzes가 5개가 아닙니다.")
        for q in quizzes:
            if len(q.get("opts", [])) != 3 or q.get("ans") not in (0, 1, 2):
                raise ValueError(f"{art['id']} 퀴즈 보기 또는 정답 인덱스가 잘못되었습니다.")

        normalized.append(art)

    return normalized


def next_issue_no(path: str) -> str:
    """기존 today.json이 있으면 호수를 1 증가시키고, 없으면 제 001호로 시작합니다."""
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                old = json.load(f)
            m = re.search(r"(\d+)", str(old.get("issueNo", "")))
            if m:
                return f"제 {int(m.group(1)) + 1:03d}호"
    except Exception:
        pass
    return "제 001호"


def main() -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[ERROR] GEMINI_API_KEY 환경 변수가 설정되지 않았습니다.", file=sys.stderr)
        sys.exit(1)

    now_kst = datetime.datetime.now(KST)
    weekday_ko = WEEKDAYS_KO[now_kst.weekday()]
    edition_date = f"{now_kst.strftime('%Y.%m.%d')} ({weekday_ko})"
    short_date = now_kst.strftime("%Y.%m.%d")
    edited_at = f"오늘 {now_kst.strftime('%H:%M')} KST 경제 3 · 정치 3 자동 정리"

    print(f"[INFO] {edition_date} 아토 브리핑 자동 생성을 시작합니다.")

    # 1. 경제면 수집 및 생성
    eco_rss = fetch_rss_items("economy", now_kst)
    print(f"[INFO] 경제 RSS {len(eco_rss)}건 수집 완료")
    if len(eco_rss) < 3:
        raise RuntimeError("경제 RSS 기사를 충분히 수집하지 못했습니다.")
    eco_raw = call_gemini_json(build_prompt("economy", eco_rss, now_kst), api_key)
    eco_articles = validate_and_normalize_articles(
        eco_raw.get("articles", []), "economy", now_kst
    )
    print("[INFO] 경제면 3편 생성 및 검증 완료")

    # 무료 티어 분당 요청 한도 보호를 위한 짧은 대기
    time.sleep(2)

    # 2. 정치면 수집 및 생성
    pol_rss = fetch_rss_items("politics", now_kst)
    print(f"[INFO] 정치 RSS {len(pol_rss)}건 수집 완료")
    if len(pol_rss) < 3:
        raise RuntimeError("정치 RSS 기사를 충분히 수집하지 못했습니다.")
    pol_raw = call_gemini_json(build_prompt("politics", pol_rss, now_kst), api_key)
    pol_articles = validate_and_normalize_articles(
        pol_raw.get("articles", []), "politics", now_kst
    )
    print("[INFO] 정치면 3편 생성 및 검증 완료")

    # 3. today.json 저장
    out_path = "today.json"
    edition = {
        "editionDate": edition_date,
        "shortDate": short_date,
        "editedAt": edited_at,
        "issueNo": next_issue_no(out_path),
        "articles": eco_articles + pol_articles,
    }

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(edition, f, ensure_ascii=False, indent=2)

    print(f"[SUCCESS] {out_path} 저장 완료 ({edition['issueNo']}, 총 {len(edition['articles'])}편)")


if __name__ == "__main__":
    main()