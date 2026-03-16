#!/usr/bin/env python3
"""
AdRelevanceFilter - 메타 광고 라이브러리 크롤링 결과 관련성 필터.

카테고리별 키워드 사전 기반으로 광고를 relevant / ambiguous / irrelevant 3단 분류.
메타 검색은 숨겨진 메타데이터로도 매칭하므로, DOM 추출 후 카피 기반 필터링이 필요.

Usage:
    python3 ad_relevance_filter.py --input meta_sunscreen_ads_50.csv --category sunscreen
    python3 ad_relevance_filter.py --input meta_sunscreen_ads_raw.json --category sunscreen --output-dir ./filtered/
"""

import argparse
import csv
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


CATEGORY_PRESETS: Dict[str, Dict[str, List[str]]] = {
    "sunscreen": {
        "primary": [
            "선크림", "선스크린", "선스틱", "선케어", "썬크림", "썬스틱",
            "자외선차단", "자외선 차단", "선블록", "sun cream", "sunscreen", "sunblock",
            "톤업선", "선쿠션", "선세럼", "선패드", "선밤", "선젤",
        ],
        "secondary": [
            "SPF", "PA+", "자외선", "UV", "차단", "톤업",
            "워터프루프", "끈적임", "보송", "백탁", "무기자차", "유기자차",
            "선팩트", "프라이머", "자차", "햇빛", "봄 햇살",
        ],
        "exclude": [
            "게임", "game", "survival", "war", "서바이벌",
            "대출", "보험", "투자", "주식", "코인",
            "다이어트", "살빼", "체중",
        ],
        "known_brands": [
            "라로슈포제", "이니스프리", "비오레", "아넷사", "메디큐브",
            "식물나라", "닥터지", "셀퓨전씨", "에뛰드", "미샤",
            "스킨아쿠아", "코파톤", "뉴트로지나", "아비노",
            "렛미인스킨랩", "PERVADO", "feelody", "블랑네이처",
            "Ph. Hubby", "파파레서피",
        ],
    },
    "moisturizer": {
        "primary": [
            "수분크림", "보습크림", "모이스처", "moisturizer", "보습제",
            "수분젤", "히알루론", "세라마이드",
        ],
        "secondary": [
            "보습", "수분", "촉촉", "건조", "장벽",
        ],
        "exclude": [
            "게임", "game", "대출", "보험",
        ],
        "known_brands": [],
    },
    "cleanser": {
        "primary": [
            "클렌저", "클렌징", "세안", "폼클렌징", "cleanser", "클렌징오일",
            "클렌징워터", "클렌징밤", "세안제",
        ],
        "secondary": [
            "거품", "버블", "모공", "각질", "딥클렌징",
        ],
        "exclude": [
            "게임", "game", "대출", "보험",
        ],
        "known_brands": [],
    },
    "diet": {
        "primary": [
            "다이어트", "체중감량", "살빼", "체지방", "diet", "감량",
            "슬리밍", "체중조절", "체중 감량", "체중 관리", "다이어트보조제",
            "지방분해", "식욕억제", "칼로리컷", "탄수차단", "지방흡수",
            "디톡스", "클렌즈주스", "단식", "간헐적단식",
        ],
        "secondary": [
            "칼로리", "kcal", "저칼로리", "제로", "무설탕", "단백질",
            "프로틴", "식이섬유", "유산균", "장건강", "대사",
            "기초대사", "포만감", "공복", "식단", "헬스", "운동",
            "바디프로필", "벌크업", "린매스", "체성분", "인바디",
            "가르시니아", "CLA", "카테킨", "키토산", "녹차추출물",
            "HCA", "L카르니틴", "지방산", "BCA", "쉐이크",
        ],
        "exclude": [
            "게임", "game", "survival", "war",
            "대출", "보험", "투자", "주식", "코인",
            "선크림", "sunscreen", "클렌저",
        ],
        "known_brands": [
            "그린몬스터", "뉴트리원", "종근당", "GNM", "콤부차",
            "다노", "닥터다이어트", "슬림바디", "이너뷰티",
            "뉴트리디데이", "칼로바이", "슈퍼바디", "바디럽",
            "정관장", "풀무원", "CJ", "대상",
            "허벌라이프", "뉴스킨", "옵티머스",
        ],
    },
}

# 스코어링 가중치
SCORE_PRIMARY = 3
SCORE_SECONDARY = 1
SCORE_EXCLUDE = -5
SCORE_BRAND = 2

# 분류 임계값
THRESHOLD_RELEVANT = 3
THRESHOLD_AMBIGUOUS = 1  # 1 ~ THRESHOLD_RELEVANT-1


@dataclass
class AdRecord:
    index: int
    library_id: str
    advertiser: str
    ad_copy: str
    start_date: str = ""
    duration: str = ""
    cta: str = ""
    landing_domain: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class ScoredAd:
    ad: AdRecord
    score: int
    label: str  # "relevant" | "ambiguous" | "irrelevant"
    matched_primary: list[str]
    matched_secondary: list[str]
    matched_exclude: list[str]
    brand_match: bool


class AdRelevanceFilter:
    def __init__(self, category: str, custom_keywords: Optional[Dict] = None):
        if custom_keywords:
            self.keywords = custom_keywords
        elif category in CATEGORY_PRESETS:
            self.keywords = CATEGORY_PRESETS[category]
        else:
            raise ValueError(f"Unknown category: {category}. Available: {list(CATEGORY_PRESETS.keys())}")
        self.category = category

    def _match_keywords(self, text: str, keywords: list[str]) -> list[str]:
        text_lower = text.lower()
        return [kw for kw in keywords if kw.lower() in text_lower]

    def score_ad(self, ad: AdRecord) -> ScoredAd:
        copy_text = ad.ad_copy
        advertiser = ad.advertiser

        # adCopy 매치 (주요 판단 근거)
        primary_hits = self._match_keywords(copy_text, self.keywords["primary"])
        secondary_hits = self._match_keywords(copy_text, self.keywords["secondary"])
        exclude_hits = self._match_keywords(copy_text, self.keywords.get("exclude", []))

        # 광고주명에서도 secondary 매치 체크 (가중치 낮음)
        adv_primary = self._match_keywords(advertiser, self.keywords["primary"])
        adv_secondary = self._match_keywords(advertiser, self.keywords["secondary"])
        adv_exclude = self._match_keywords(advertiser, self.keywords.get("exclude", []))

        primary_hits = list(set(primary_hits + adv_primary))
        secondary_hits = list(set(secondary_hits + adv_secondary))
        exclude_hits = list(set(exclude_hits + adv_exclude))

        # 브랜드 매치
        known_brands = self.keywords.get("known_brands", [])
        brand_match = bool(self._match_keywords(advertiser, known_brands))

        # 스코어 계산
        score = (
            len(primary_hits) * SCORE_PRIMARY
            + len(secondary_hits) * SCORE_SECONDARY
            + len(exclude_hits) * SCORE_EXCLUDE
            + (SCORE_BRAND if brand_match else 0)
        )

        # 분류
        if score >= THRESHOLD_RELEVANT:
            label = "relevant"
        elif score >= THRESHOLD_AMBIGUOUS:
            label = "ambiguous"
        else:
            label = "irrelevant"

        return ScoredAd(
            ad=ad,
            score=score,
            label=label,
            matched_primary=primary_hits,
            matched_secondary=secondary_hits,
            matched_exclude=exclude_hits,
            brand_match=brand_match,
        )

    def filter_ads(self, ads: list[AdRecord]) -> Dict[str, List[ScoredAd]]:
        results: Dict[str, List[ScoredAd]] = {
            "relevant": [],
            "ambiguous": [],
            "irrelevant": [],
        }
        for ad in ads:
            scored = self.score_ad(ad)
            results[scored.label].append(scored)
        return results


# ── 입력 파싱 ──────────────────────────────────────────────

def load_csv(path: str) -> list[AdRecord]:
    ads = []
    with open(path, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            ads.append(AdRecord(
                index=int(row.get("No", 0)),
                library_id=row.get("LibraryID", ""),
                advertiser=row.get("Advertiser", ""),
                ad_copy=row.get("AdCopy", ""),
                start_date=row.get("StartDate", ""),
                duration=row.get("Duration", ""),
                cta=row.get("CTA", ""),
                raw=dict(row),
            ))
    return ads


def load_json(path: str) -> list[AdRecord]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)

    # raw JSON: {"total": N, "ads": [...]} 또는 bare list [...]
    if isinstance(data, dict) and "ads" in data:
        items = data["ads"]
    elif isinstance(data, list):
        items = data
    else:
        raise ValueError(f"Unrecognized JSON structure in {path}")

    ads = []
    for i, item in enumerate(items):
        # ads_extracted.json 포맷
        if "body_text" in item:
            ads.append(AdRecord(
                index=item.get("index", i),
                library_id=item.get("library_id", ""),
                advertiser=item.get("advertiser_name", ""),
                ad_copy=item.get("body_text", ""),
                start_date=item.get("date_started", ""),
                raw=item,
            ))
        # meta_sunscreen_ads_raw.json 포맷
        else:
            ads.append(AdRecord(
                index=i + 1,
                library_id=item.get("libraryId", ""),
                advertiser=item.get("advertiser", ""),
                ad_copy=item.get("adCopy", ""),
                start_date=item.get("startDate", ""),
                duration=item.get("duration", ""),
                cta=item.get("cta", ""),
                landing_domain=item.get("landingDomain", ""),
                raw=item,
            ))
    return ads


def load_input(path: str) -> list[AdRecord]:
    ext = Path(path).suffix.lower()
    if ext == ".csv":
        return load_csv(path)
    elif ext == ".json":
        return load_json(path)
    else:
        raise ValueError(f"Unsupported file format: {ext}. Use .csv or .json")


# ── 출력 ──────────────────────────────────────────────────

def scored_to_dict(scored: ScoredAd) -> dict:
    return {
        "index": scored.ad.index,
        "library_id": scored.ad.library_id,
        "advertiser": scored.ad.advertiser,
        "ad_copy": scored.ad.ad_copy,
        "start_date": scored.ad.start_date,
        "score": scored.score,
        "matched_primary": scored.matched_primary,
        "matched_secondary": scored.matched_secondary,
        "matched_exclude": scored.matched_exclude,
        "brand_match": scored.brand_match,
    }


def save_results(results: Dict[str, List[ScoredAd]], output_dir: str, category: str):
    os.makedirs(output_dir, exist_ok=True)

    for label in ("relevant", "ambiguous", "irrelevant"):
        items = [scored_to_dict(s) for s in results[label]]
        out_path = os.path.join(output_dir, f"filtered_{label}.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)

    # 리포트
    total = sum(len(v) for v in results.values())
    report_lines = [
        f"=== Ad Relevance Filter Report ===",
        f"Category: {category}",
        f"Total ads: {total}",
        f"",
        f"  relevant:   {len(results['relevant']):3d} ({len(results['relevant'])/total*100:.0f}%)" if total else "",
        f"  ambiguous:  {len(results['ambiguous']):3d} ({len(results['ambiguous'])/total*100:.0f}%)" if total else "",
        f"  irrelevant: {len(results['irrelevant']):3d} ({len(results['irrelevant'])/total*100:.0f}%)" if total else "",
        f"",
        f"--- Relevant ({len(results['relevant'])}) ---",
    ]
    for s in results["relevant"]:
        report_lines.append(f"  #{s.ad.index:3d} [{s.score:+d}] {s.ad.advertiser}: {s.ad.ad_copy[:60]}")

    report_lines.append(f"\n--- Ambiguous ({len(results['ambiguous'])}) ---")
    for s in results["ambiguous"]:
        kw = ", ".join(s.matched_secondary) if s.matched_secondary else "(brand only)"
        report_lines.append(f"  #{s.ad.index:3d} [{s.score:+d}] {s.ad.advertiser}: {s.ad.ad_copy[:60]}  ← {kw}")

    report_lines.append(f"\n--- Irrelevant ({len(results['irrelevant'])}) ---")
    for s in results["irrelevant"]:
        reason = ", ".join(s.matched_exclude) if s.matched_exclude else "no keyword match"
        report_lines.append(f"  #{s.ad.index:3d} [{s.score:+d}] {s.ad.advertiser}: {s.ad.ad_copy[:60]}  ← {reason}")

    report_text = "\n".join(report_lines)
    report_path = os.path.join(output_dir, "filter_report.txt")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(report_text)

    print(report_text)
    print(f"\nFiles saved to: {output_dir}/")


# ── CLI ──────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Filter Meta ad library crawl results by relevance")
    parser.add_argument("--input", "-i", required=True, help="Input file (.csv or .json)")
    parser.add_argument("--category", "-c", required=True, help=f"Category preset: {list(CATEGORY_PRESETS.keys())}")
    parser.add_argument("--output-dir", "-o", default="./filtered", help="Output directory (default: ./filtered)")
    args = parser.parse_args()

    ads = load_input(args.input)
    print(f"Loaded {len(ads)} ads from {args.input}")

    filt = AdRelevanceFilter(category=args.category)
    results = filt.filter_ads(ads)
    save_results(results, args.output_dir, args.category)


if __name__ == "__main__":
    main()
