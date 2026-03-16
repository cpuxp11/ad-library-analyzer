#!/usr/bin/env python3
"""
Meta Ad Library GraphQL Scraper (No-Login Version)
curl_cffi로 TLS 핑거프린트 우회 + 챌린지 자동 통과 → 로그인 없이 광고 수집.

Usage:
    python3 fb_ad_scraper.py --query "선크림" --country KR
    python3 fb_ad_scraper.py --query "선크림" --country KR --output sunscreen_all.json --raw
"""

import argparse
import json
import re
import sys
import time
import random
import uuid
from datetime import datetime
from pathlib import Path

try:
    from curl_cffi import requests
except ImportError:
    print("[!] curl_cffi 필요: pip install curl_cffi")
    sys.exit(1)


GRAPHQL_URL = "https://www.facebook.com/api/graphql/"
AD_LIBRARY_URL = "https://www.facebook.com/ads/library/"
DOC_ID_SEARCH = "8539922039449935"  # AdLibrarySearchPaginationQuery


class FbAdLibraryScraper:
    def __init__(self):
        self.session = requests.Session(impersonate="chrome120")
        self.lsd = None

    def init_session(self):
        """facebook.com 방문 → 쿠키 획득 → Ad Library 챌린지 통과 → LSD 토큰 추출"""
        # 1) facebook.com 방문하여 datr 쿠키 획득
        print("[1/3] 세션 초기화...")
        self.session.get("https://www.facebook.com/")
        print(f"  쿠키 획득: {list(self.session.cookies.keys())}")

        # 2) Ad Library 접근 (챌린지 자동 처리)
        resp = self.session.get(
            AD_LIBRARY_URL,
            params={
                "active_status": "active",
                "ad_type": "all",
                "country": "KR",
                "q": "test",
                "search_type": "keyword_unordered",
            },
        )

        # 챌린지 감지 및 통과
        if resp.status_code == 403 and "__rd_verif" in resp.text:
            match = re.search(r"fetch\('([^']+)'", resp.text)
            if match:
                verify_path = match.group(1)
                verify_url = (
                    "https://www.facebook.com" + verify_path
                    if verify_path.startswith("/")
                    else verify_path
                )
                self.session.get(verify_url)
                # 재시도
                resp = self.session.get(
                    AD_LIBRARY_URL,
                    params={
                        "active_status": "active",
                        "ad_type": "all",
                        "country": "KR",
                        "q": "test",
                    },
                )

        if resp.status_code != 200:
            print(f"[!] Ad Library 접근 실패: {resp.status_code}")
            sys.exit(1)

        # 3) LSD 토큰 추출
        for pattern in [
            r'"LSD",\[\],\{"token":"([^"]+)"\}',
            r'"lsd":"([^"]+)"',
            r'name="lsd"\s+value="([^"]+)"',
        ]:
            match = re.search(pattern, resp.text)
            if match:
                self.lsd = match.group(1)
                break

        if not self.lsd:
            print("[!] LSD 토큰 추출 실패")
            with open("debug_page.html", "w", encoding="utf-8") as f:
                f.write(resp.text[:10000])
            print("  디버그 → debug_page.html")
            sys.exit(1)

        print(f"  LSD: {self.lsd[:20]}...")
        print("  [+] 세션 준비 완료")

    def search_ads(self, query: str, countries: list, cursor: str = None, first: int = 30):
        """GraphQL로 광고 검색 (1페이지)"""
        variables = {
            "activeStatus": "active",
            "adType": "ALL",
            "bylines": [],
            "collationToken": str(uuid.uuid4()),
            "contentLanguages": [],
            "countries": countries,
            "cursor": cursor,
            "first": first,
            "pageIDs": [],
            "queryString": query,
            "searchType": "keyword_unordered",
            "sessionID": str(uuid.uuid4()),
            "viewAllPageID": "",
        }

        payload = {
            "fb_api_caller_class": "RelayModern",
            "fb_api_req_friendly_name": "AdLibrarySearchPaginationQuery",
            "variables": json.dumps(variables),
            "doc_id": DOC_ID_SEARCH,
            "server_timestamps": "true",
        }

        headers = {
            "content-type": "application/x-www-form-urlencoded",
            "origin": "https://www.facebook.com",
            "referer": AD_LIBRARY_URL,
            "x-fb-friendly-name": "AdLibrarySearchPaginationQuery",
            "x-fb-lsd": self.lsd,
            "x-asbd-id": "129477",
        }

        resp = self.session.post(GRAPHQL_URL, headers=headers, data=payload)

        if resp.status_code != 200:
            print(f"[!] GraphQL 실패: {resp.status_code}")
            print(f"    {resp.text[:500]}")
            return None

        # Facebook은 여러 JSON을 줄바꿈으로 연결해서 보내는 경우 있음
        text = resp.text.strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            if "\n" in text:
                return json.loads(text.split("\n")[0])
            print(f"[!] JSON 파싱 실패: {text[:300]}")
            return None

    def scrape_all(self, query: str, countries: list, max_pages: int = 20) -> list:
        """페이지네이션으로 전체 광고 수집"""
        print(f"\n[2/3] '{query}' 광고 수집 (국가: {', '.join(countries)})")

        all_ads = []
        cursor = None

        for page_num in range(1, max_pages + 1):
            data = self.search_ads(query, countries, cursor=cursor)

            if not data:
                print(f"  [{page_num}] 응답 실패, 중단")
                break

            # 응답 구조 파싱
            try:
                conn = data["data"]["ad_library_main"]["search_results_connection"]
            except (KeyError, TypeError):
                # 첫 페이지 실패 시 원본 응답 디버그
                print(f"  [{page_num}] 예상과 다른 응답:")
                debug_str = json.dumps(data, ensure_ascii=False, indent=2)
                print(debug_str[:1500])
                # raw 저장
                with open("debug_graphql_response.json", "w", encoding="utf-8") as f:
                    f.write(debug_str)
                print("  → debug_graphql_response.json 저장됨")
                break

            edges = conn.get("edges", [])
            page_info = conn.get("page_info", {})

            page_ads = []
            for edge in edges:
                collated = edge.get("collated_results", [])
                if collated:
                    page_ads.extend(collated)
                elif "node" in edge:
                    page_ads.append(edge["node"])

            all_ads.extend(page_ads)
            print(f"  [{page_num}] +{len(page_ads)}건 (누적 {len(all_ads)}건)")

            has_next = page_info.get("has_next_page", False)
            cursor = page_info.get("end_cursor")

            if not has_next or not cursor:
                print("  마지막 페이지 도달")
                break

            time.sleep(random.uniform(1.5, 3.5))

        return all_ads

    @staticmethod
    def normalize_ad(raw_ad: dict, index: int = 0) -> dict:
        """GraphQL 광고를 정규화 포맷으로 변환"""
        snapshot = raw_ad.get("snapshot", {})

        # 카피 텍스트 (여러 위치 시도)
        ad_copy = ""
        if isinstance(snapshot.get("body"), dict):
            ad_copy = snapshot["body"].get("text", "")
        elif isinstance(snapshot.get("body"), str):
            ad_copy = snapshot["body"]

        if not ad_copy and snapshot.get("cards"):
            cards = snapshot["cards"]
            if cards and isinstance(cards[0], dict):
                ad_copy = cards[0].get("body", "")

        if not ad_copy:
            ad_copy = snapshot.get("link_description", "") or ""

        title = ""
        if isinstance(snapshot.get("title"), dict):
            title = snapshot["title"].get("text", "")
        elif isinstance(snapshot.get("title"), str):
            title = snapshot["title"]

        return {
            "index": index,
            "libraryId": str(raw_ad.get("ad_archive_id", raw_ad.get("adArchiveID", ""))),
            "advertiser": raw_ad.get("page_name", raw_ad.get("pageName", "")),
            "pageId": str(raw_ad.get("page_id", raw_ad.get("pageID", ""))),
            "startDate": str(raw_ad.get("start_date", raw_ad.get("startDate", ""))),
            "adCopy": ad_copy,
            "title": title,
            "cta": snapshot.get("cta_text", "") or "",
            "isActive": raw_ad.get("is_active", True),
        }


def main():
    parser = argparse.ArgumentParser(description="Meta Ad Library GraphQL Scraper (No-Login)")
    parser.add_argument("--query", "-q", required=True, help="검색 키워드")
    parser.add_argument("--country", "-c", default="KR", help="국가 코드 (기본: KR)")
    parser.add_argument("--max-pages", "-p", type=int, default=20, help="최대 페이지 수 (기본: 20)")
    parser.add_argument("--output", "-o", default=None, help="출력 JSON 파일명")
    parser.add_argument("--raw", action="store_true", help="원본 GraphQL 응답 그대로 저장")
    args = parser.parse_args()

    scraper = FbAdLibraryScraper()
    scraper.init_session()

    countries = [args.country.upper()]
    raw_ads = scraper.scrape_all(args.query, countries, max_pages=args.max_pages)

    if not raw_ads:
        print("[!] 수집된 광고 없음")
        sys.exit(1)

    # 출력 데이터 구성
    if args.raw:
        output_data = {"total": len(raw_ads), "query": args.query, "ads": raw_ads}
    else:
        normalized = [scraper.normalize_ad(ad, i + 1) for i, ad in enumerate(raw_ads)]
        output_data = {"total": len(normalized), "query": args.query, "ads": normalized}

    # 저장
    if not args.output:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        args.output = f"meta_{args.query}_ads_{timestamp}.json"

    output_path = Path(__file__).parent / args.output
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output_data, f, ensure_ascii=False, indent=2)

    print(f"\n[3/3] 완료! {len(raw_ads)}개 광고 → {output_path}")
    return str(output_path)


if __name__ == "__main__":
    main()
