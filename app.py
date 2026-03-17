    return True
            if new_first and new_first != old_first_title:
                return True
            page.wait_for_timeout(150)
        return False


class RegionTabScrollCollector(GenericRepeatHtmlCollector):
    REGION_NAMES = [
        "서울", "경기", "인천", "강원", "광주", "대전", "대구", "부산",
        "울산", "세종", "경남", "경북", "전남", "전북", "충남", "충북", "제주"
    ]

    def collect(self, page) -> List[StoreRow]:
        rows = []
        seen = set()
        regions = self.analysis.detected_regions or self.REGION_NAMES

        for region in regions:
            clicked = self._click_region(page, region)
            if not clicked:
                continue
            page.wait_for_timeout(700)

            current_rows = super().collect(page)
            for row in current_rows:
                row.source_strategy = "REGION_TAB_SCROLL"
                k = identity_key(row.brand, row.store_name, row.address)
                if k not in seen:
                    seen.add(k)
                    rows.append(row)
        return rows

    def _click_region(self, page, name: str) -> bool:
        js = f"""
        ((target) => {{
          for (const el of document.querySelectorAll('a, button, li, span, div')) {{
            const txt = (el.innerText || '').trim();
            if (txt === target) {{
              el.click();
              return true;
            }}
          }}
          return false;
        }})({name!r})
        """
        return bool(page.evaluate(js))


class XhrJsonApiCollector(BaseCollector):
    def collect(self, page) -> List[StoreRow]:
        rows = []
        seen = set()

        candidates = self.analysis.api_candidates or self.analysis.xhr_candidates
        urls = []
        for item in candidates:
            url = item.split(" | ")[0].strip()
            if url and url not in urls:
                urls.append(url)

        session = requests.Session()
        session.headers.update({
            "User-Agent": "Mozilla/5.0",
            "Referer": self.store_page_url or self.homepage_url or "",
            "Accept": "application/json, text/plain, */*",
        })

        for url in urls[:10]:
            try:
                resp = session.get(url, timeout=20)
                resp.raise_for_status()
                data = resp.json()
            except Exception:
                continue

            extracted = self._extract_from_json(data, url)
            for row in extracted:
                key = identity_key(row.brand, row.store_name, row.address)
                if key not in seen:
                    seen.add(key)
                    rows.append(row)

        return rows

    def _extract_from_json(self, data, url: str) -> List[StoreRow]:
        rows = []

        def visit(obj):
            if isinstance(obj, dict):
                store_name = normalize_text(
                    obj.get("store_name2")
                    or obj.get("store_name")
                    or obj.get("name")
                    or obj.get("title")
                    or ""
                )
                address = normalize_text(
                    obj.get("store_address")
                    or obj.get("address")
                    or obj.get("addr")
                    or ""
                )
                phone = normalize_text(
                    obj.get("store_tel")
                    or obj.get("phone")
                    or obj.get("tel")
                    or ""
                )
                lat = to_float_or_none(
                    obj.get("lat")
                    or obj.get("store_lat")
                    or obj.get("y")
                    or obj.get("latitude")
                )
                lng = to_float_or_none(
                    obj.get("lng")
                    or obj.get("store_lng")
                    or obj.get("x")
                    or obj.get("longitude")
                )

                if store_name and address:
                    rows.append(StoreRow(
                        brand=self.brand,
                        store_name=store_name,
                        address=address,
                        phone=phone,
                        lat=lat,
                        lng=lng,
                        source_strategy="XHR_JSON_API",
                        source_url=url,
                    ))

                for v in obj.values():
                    visit(v)

            elif isinstance(obj, list):
                for x in obj:
                    visit(x)

        visit(data)

        dedup = []
        seen = set()
        for row in rows:
            key = identity_key(row.brand, row.store_name, row.address)
            if key not in seen:
                seen.add(key)
                dedup.append(row)
        return dedup


class LatLngGridApiCollector(BaseCollector):
    KOREA_MIN_LAT = 33.0
    KOREA_MAX_LAT = 38.8
    KOREA_MIN_LNG = 124.5
    KOREA_MAX_LNG = 131.0

    ROOT_LAT_STEP = 0.5
    ROOT_LNG_STEP = 0.5
    API_LIMIT_SUSPECT = 18
    MAX_DEPTH = 5

    def collect(self, page) -> List[StoreRow]:
        api_url = self._best_api_url()
        if not api_url:
            print(f"{self.brand}: API URL을 찾지 못했습니다.")
            return []

        print(f"{self.brand}: LATLNG_GRID_API 시작")
        print(f"{self.brand}: api_url = {api_url}")

        session = requests.Session()
        session.headers.update({
            "User-Agent": "Mozilla/5.0",
            "Referer": self.store_page_url or self.homepage_url or "",
            "Accept": "application/json, text/plain, */*",
        })

        out_rows = []
        global_seen = set()
        visited_points = set()

        total_root_cells = 0
        lat_probe = self.KOREA_MIN_LAT
        while lat_probe < self.KOREA_MAX_LAT:
            next_lat_probe = min(lat_probe + self.ROOT_LAT_STEP, self.KOREA_MAX_LAT)
            lng_probe = self.KOREA_MIN_LNG
            while lng_probe < self.KOREA_MAX_LNG:
                next_lng_probe = min(lng_probe + self.ROOT_LNG_STEP, self.KOREA_MAX_LNG)
                total_root_cells += 1
                lng_probe = next_lng_probe
            lat_probe = next_lat_probe

        processed_root_cells = 0

        lat = self.KOREA_MIN_LAT
        while lat < self.KOREA_MAX_LAT:
            next_lat = min(lat + self.ROOT_LAT_STEP, self.KOREA_MAX_LAT)
            center_lat = (lat + next_lat) / 2

            lng = self.KOREA_MIN_LNG
            while lng < self.KOREA_MAX_LNG:
                next_lng = min(lng + self.ROOT_LNG_STEP, self.KOREA_MAX_LNG)
                center_lng = (lng + next_lng) / 2

                processed_root_cells += 1
                print(
                    f"{self.brand}: 루트셀 진행 {processed_root_cells}/{total_root_cells} | "
                    f"center=({center_lat:.4f}, {center_lng:.4f}) | "
                    f"현재 고유점포={len(global_seen)}"
                )

                self._collect_cell(
                    session=session,
                    api_url=api_url,
                    center_lat=center_lat,
                    center_lng=center_lng,
                    min_lat=lat,
                    max_lat=next_lat,
                    min_lng=lng,
                    max_lng=next_lng,
                    depth=0,
                    global_seen=global_seen,
                    out_rows=out_rows,
                    visited_points=visited_points,
                )

                lng = next_lng
            lat = next_lat

        print(f"{self.brand}: LATLNG_GRID_API 종료 | 최종 고유점포={len(out_rows)}")
        return out_rows

    def _best_api_url(self) -> Optional[str]:
        for item in self.analysis.api_candidates:
            url = item.split(" | ")[0].strip()
            if "store.php" in url.lower():
                return url
        for item in self.analysis.api_candidates:
            url = item.split(" | ")[0].strip()
            if "lat=" in url.lower() and "lng=" in url.lower():
                return url.split("?")[0]
        return None

    def _fetch_json(self, session, api_url: str, lat: float, lng: float):
        resp = session.get(
            api_url,
            params={"lat": f"{lat:.6f}", "lng": f"{lng:.6f}"},
            timeout=20,
        )
        resp.raise_for_status()
        return resp.json()

    def _parse_positions(self, data, api_url: str):
        rows = []
        positions = []

        if isinstance(data, dict):
            if isinstance(data.get("positions"), list):
                positions = data["positions"]
            elif isinstance(data.get("data"), list):
                positions = data["data"]
            elif isinstance(data.get("stores"), list):
                positions = data["stores"]

        for item in positions:
            if not isinstance(item, dict):
                continue

            store_name = normalize_text(
                item.get("store_name2")
                or item.get("store_name")
                or item.get("name")
                or item.get("title")
                or ""
            )
            address = normalize_text(
                item.get("store_address")
                or item.get("address")
                or item.get("addr")
                or ""
            )
            phone = normalize_text(
                item.get("store_tel")
                or item.get("phone")
                or item.get("tel")
                or ""
            )
            lat = to_float_or_none(
                item.get("lat")
                or item.get("store_lat")
                or item.get("y")
                or item.get("latitude")
            )
            lng = to_float_or_none(
                item.get("lng")
                or item.get("store_lng")
                or item.get("x")
                or item.get("longitude")
            )

            if store_name and address:
                rows.append(StoreRow(
                    brand=self.brand,
                    store_name=store_name,
                    address=address,
                    phone=phone,
                    lat=lat,
                    lng=lng,
                    source_strategy="LATLNG_GRID_API",
                    source_url=api_url,
                ))

        dedup = []
        seen = set()
        for row in rows:
            key = identity_key(row.brand, row.store_name, row.address)
            if key not in seen:
                seen.add(key)
                dedup.append(row)
        return dedup

    def _subdivide_centers(self, min_lat, max_lat, min_lng, max_lng):
        mid_lat = (min_lat + max_lat) / 2
        mid_lng = (min_lng + max_lng) / 2
        return [
            ((min_lat + mid_lat) / 2, (min_lng + mid_lng) / 2, min_lat, mid_lat, min_lng, mid_lng),
            ((min_lat + mid_lat) / 2, (mid_lng + max_lng) / 2, min_lat, mid_lat, mid_lng, max_lng),
            ((mid_lat + max_lat) / 2, (min_lng + mid_lng) / 2, mid_lat, max_lat, min_lng, mid_lng),
            ((mid_lat + max_lat) / 2, (mid_lng + max_lng) / 2, mid_lat, max_lat, mid_lng, max_lng),
        ]

    def _collect_cell(
        self,
        session,
        api_url,
        center_lat,
        center_lng,
        min_lat,
        max_lat,
        min_lng,
        max_lng,
        depth,
        global_seen,
        out_rows,
        visited_points,
    ):
        point_key = f"{center_lat:.6f}|{center_lng:.6f}"
        if point_key in visited_points:
            return
        visited_points.add(point_key)

        try:
            data = self._fetch_json(session, api_url, center_lat, center_lng)
        except Exception as e:
            print(
                f"{self.brand}: API 실패 | depth={depth} | "
                f"center=({center_lat:.4f}, {center_lng:.4f}) | {e}"
            )
            return

        rows = self._parse_positions(data, api_url)

        before_count = len(global_seen)

        for row in rows:
            key = identity_key(row.brand, row.store_name, row.address)
            if key not in global_seen:
                global_seen.add(key)
                out_rows.append(row)

        added_count = len(global_seen) - before_count

        print(
            f"{self.brand}: depth={depth} | "
            f"center=({center_lat:.4f}, {center_lng:.4f}) | "
            f"rows={len(rows)} | added={added_count} | total_unique={len(global_seen)}"
        )

        should_split = (len(rows) >= self.API_LIMIT_SUSPECT) or (depth == 0 and len(rows) >= 10)

        if should_split and depth < self.MAX_DEPTH:
            print(
                f"{self.brand}: depth={depth} 분할 진행 | "
                f"box=({min_lat:.4f}~{max_lat:.4f}, {min_lng:.4f}~{max_lng:.4f})"
            )

            for sub_center_lat, sub_center_lng, sub_min_lat, sub_max_lat, sub_min_lng, sub_max_lng in self._subdivide_centers(
                min_lat, max_lat, min_lng, max_lng
            ):
                self._collect_cell(
                    session=session,
                    api_url=api_url,
                    center_lat=sub_center_lat,
                    center_lng=sub_center_lng,
                    min_lat=sub_min_lat,
                    max_lat=sub_max_lat,
                    min_lng=sub_min_lng,
                    max_lng=sub_max_lng,
                    depth=depth + 1,
                    global_seen=global_seen,
                    out_rows=out_rows,
                    visited_points=visited_points,
                )


class IframeHtmlCollector(BaseCollector):
    def collect(self, page) -> List[StoreRow]:
        return []


class MapMarkerDetailCollector(BaseCollector):
    def collect(self, page) -> List[StoreRow]:
        return []


class StrategyRunner:
    COLLECTOR_MAP = {
        "PAGINATION_HTML": PaginationHtmlCollector,
        "REGION_TAB_SCROLL": RegionTabScrollCollector,
        "XHR_JSON_API": XhrJsonApiCollector,
        "LATLNG_GRID_API": LatLngGridApiCollector,
        "IFRAME_HTML": IframeHtmlCollector,
        "MAP_MARKER_DETAIL": MapMarkerDetailCollector,
        "GENERIC_REPEAT_HTML": GenericRepeatHtmlCollector,
    }

    FALLBACK_ORDER = [
        "LATLNG_GRID_API",
        "XHR_JSON_API",
        "PAGINATION_HTML",
        "REGION_TAB_SCROLL",
        "GENERIC_REPEAT_HTML",
    ]

    def run(self, page, analysis, preferred_strategy: Optional[str] = None):
        tried = []

        strategies = []
        if preferred_strategy:
            strategies.append(preferred_strategy)

        primary = analysis.suggested_strategy
        if primary and primary not in strategies:
            strategies.append(primary)

        for s in self.FALLBACK_ORDER:
            if s not in strategies:
                strategies.append(s)

        print(f"{analysis.brand}: 전략 실행 시작 | preferred={preferred_strategy} | suggested={analysis.suggested_strategy}")

        for strategy in strategies:
            collector_cls = self.COLLECTOR_MAP.get(strategy)
            if not collector_cls:
                continue

            print(f"{analysis.brand}: 전략 시도 -> {strategy}")
            tried.append(strategy)

            collector = collector_cls(
                brand=analysis.brand,
                homepage_url=analysis.homepage_url,
                store_page_url=analysis.store_page_url,
                analysis=analysis,
            )

            try:
                rows = collector.collect(page)
            except Exception as e:
                print(f"{analysis.brand}: 전략 실패 -> {strategy} | {e}")
                rows = []

            if rows:
                analysis.notes.append(f"실제 수집 성공 전략: {strategy}")
                return strategy, rows

        analysis.notes.append(f"수집 실패. 시도 전략: {tried}")
        return "NONE", []


# =========================================================
# Engine
# =========================================================

class FranchiseAutoEngine:
    def __init__(self):
        self.locator = SiteLocator(use_web_discovery=True)
        self.analyzer = SiteAnalyzer()
        self.runner = StrategyRunner()

    def process_brand(self, brand: str, page):
        cached = get_cached_analysis(brand)

        homepage_url = None
        store_page_url = None
        preferred_strategy = None

        if cached and cached.get("last_success") == 1:
            homepage_url = cached.get("homepage_url")
            store_page_url = cached.get("store_page_url")
            preferred_strategy = cached.get("actual_strategy")
            print(f"{brand}: 캐시된 전략 우선 사용 -> {preferred_strategy}")
        else:
            homepage_url, store_page_url = self.locator.resolve(brand)

        target_url = store_page_url or homepage_url
        if not target_url:
            raise ValueError(f"{brand}: 홈페이지/매장찾기 URL 힌트를 찾지 못했습니다.")

        print(f"{brand}: 페이지 접속 시작 -> {target_url}")
        self.analyzer.attach_network_logger(page, max_candidates=30)
        page.goto(target_url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(1500)
        print(f"{brand}: 페이지 접속 완료")

        if homepage_url and not store_page_url and page.url == homepage_url:
            print(f"{brand}: 홈페이지에서 매장찾기 링크 추정 중")
            guessed = self.locator.guess_store_links_from_homepage(page, homepage_url)
            if guessed:
                store_page_url = guessed[0]
                print(f"{brand}: 추정된 매장찾기 URL -> {store_page_url}")
                page.goto(store_page_url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(1500)

        if brand == "메가커피":
            print(f"{brand}: 빠른 분석 모드 진입")
            quick_api_candidates = [
                x for x in self.analyzer.network_urls
                if "store.php" in x.lower() or ("lat=" in x.lower() and "lng=" in x.lower())
            ]

            if quick_api_candidates:
                print(f"{brand}: 빠른 API 후보 발견 -> {len(quick_api_candidates)}개")
                analysis = AnalysisResult(
                    brand=brand,
                    homepage_url=homepage_url,
                    store_page_url=store_page_url,
                    final_url=page.url,
                    has_iframe=False,
                    iframe_urls=[],
                    has_numeric_pagination=False,
                    visible_page_numbers=[],
                    has_region_tabs=False,
                    detected_regions=[],
                    repeating_list_selectors=[],
                    xhr_candidates=self.analyzer.network_urls[:30],
                    api_candidates=quick_api_candidates[:10],
                    map_related_scripts=[],
                    suggested_strategy="LATLNG_GRID_API",
                    notes=["메가커피 빠른 분석 모드에서 store.php 기반 API 후보를 바로 사용했습니다."],
                )
            else:
                print(f"{brand}: 빠른 API 후보 없음 -> 일반 분석으로 전환")
                analysis = self.analyzer.analyze(
                    brand=brand,
                    page=page,
                    homepage_url=homepage_url,
                    store_page_url=store_page_url,
                )
        else:
            analysis = self.analyzer.analyze(
                brand=brand,
                page=page,
                homepage_url=homepage_url,
                store_page_url=store_page_url,
            )

        actual_strategy, rows = self.runner.run(
            page=page,
            analysis=analysis,
            preferred_strategy=preferred_strategy,
        )

        if actual_strategy != "NONE":
            analysis.suggested_strategy = actual_strategy

        return analysis, actual_strategy, rows


# =========================================================
# 메인
# =========================================================

def main():
    target_brands = parse_user_brands()

    init_db()
    engine = FranchiseAutoEngine()

    browser: Optional[Browser] = None
    all_rows = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=False)
            page = browser.new_page(viewport={"width": 1600, "height": 950})

            for brand in target_brands:
                print(f"\n=== {brand} 분석 시작 ===")
                try:
                    analysis, actual_strategy, rows = engine.process_brand(brand, page)
                    save_analysis(
                        result=analysis,
                        actual_strategy=actual_strategy,
                        success_count=len(rows),
                        last_success=(len(rows) > 0),
                    )
                    all_rows.extend(rows)

                    print(f"{brand}: 분석 전략 = {analysis.suggested_strategy}")
                    print(f"{brand}: 실제 성공 전략 = {actual_strategy}")
                    print(f"{brand}: 최종 수집 건수 = {len(rows)}")
                    for note in analysis.notes[:5]:
                        print(f"- {note}")

                except Exception as e:
                    print(f"{brand}: 오류 -> {e}")

    except KeyboardInterrupt:
        print("\n사용자 중단 감지")
    finally:
        if browser:
            try:
                browser.close()
            except Exception:
                pass

    inserted = bulk_insert_stores(all_rows)
    print(f"\n전체 수집 후보 수: {len(all_rows)}")
    print(f"실제 신규 저장 수: {inserted}")

    export_csv()
    export_analysis_json()
    print_summary()
    print_validation_report()
    print("완료")


if __name__ == "__main__":
    main()