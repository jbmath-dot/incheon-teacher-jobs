import html
import json
import re
import time
from datetime import datetime
from urllib.parse import parse_qs, urljoin, urlparse
from zoneinfo import ZoneInfo

import requests
import urllib3
from bs4 import BeautifulSoup

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# 1차 소스: 인천광역시교육청 채용공고 게시판
ICE_BASE_URL = "https://www.ice.go.kr"
ICE_LIST_URL = f"{ICE_BASE_URL}/ice/na/ntt/selectNttList.do"
ICE_DETAIL_URL = f"{ICE_BASE_URL}/ice/na/ntt/selectNttInfo.do"
ICE_BOARD_PARAMS = {"mi": "10997", "bbsId": "1981"}

# 2차 대체 소스 1: 인사혁신처 나라일터
GOJOBS_BASE_URL = "https://www.gojobs.go.kr"
GOJOBS_LIST_URL = f"{GOJOBS_BASE_URL}/apmList.do"
GOJOBS_DETAIL_URL = f"{GOJOBS_BASE_URL}/apmView.do"

# 2차 대체 소스 2: 인천일자리플랫폼
INCHEON_JOBS_BASE_URL = "https://www.incheon.go.kr"
INCHEON_JOBS_LIST_URL = f"{INCHEON_JOBS_BASE_URL}/jobs/main/recruit/public/list.do"
INCHEON_JOBS_VIEW_URL = f"{INCHEON_JOBS_BASE_URL}/jobs/main/recruit/public/view.do"

# 필터 조건 설정 (2026년 7월 행정체제 개편으로 동구는 '제물포구'로 표기됨)
TARGET_REGIONS = ["남동구", "제물포구", "미추홀구", "연수구", "동구"]
ALL_INCHEON_DISTRICTS = [
    "남동구",
    "제물포구",
    "동구",
    "미추홀구",
    "연수구",
    "중구",
    "영종구",
    "부평구",
    "계양구",
    "서구",
    "서해구",
    "검단구",
    "강화군",
    "옹진군",
]
TARGET_SUBJECTS = ["수학", "과학", "통합과학", "물리", "화학", "생물", "지구과학"]
SHORT_TERM_KEYWORDS = [
    "1개월",
    "2개월",
    "3개월",
    "4개월",
    "5개월",
    "6개월",
    "1학기",
    "2학기",
    "단기",
    "시간강사만",
]
NON_TEACHER_KEYWORDS = [
    "기간제근로자",
    "조리원",
    "조리종사원",
    "조리실무사",
    "행정실무사",
    "교무행정실무사",
    "시설관리",
    "운전원",
    "청사미화",
    "환경미화",
    "우정실무원",
    "생활지원사",
]
TEACHER_KEYWORDS = ["교사", "교원", "담임", "교과"]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}


class GeoBlockedError(RuntimeError):
    """ice.go.kr 해외 IP 리다이렉트(/law/main.do) 차단 감지 예외"""


def safe_request(
    session: requests.Session,
    method: str,
    url: str,
    referer: str | None = None,
    timeout: int = 20,
    retries: int = 2,
    **kwargs,
) -> requests.Response:
    """국내 공공기관 SSL 인증서 체인 이슈 및 일시적 네트워크 오류를 대비한 요청 래퍼"""
    req_headers = dict(HEADERS)
    if referer:
        req_headers["Referer"] = referer
    if "headers" in kwargs:
        req_headers.update(kwargs.pop("headers"))

    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            try:
                resp = session.request(method, url, headers=req_headers, timeout=timeout, verify=True, **kwargs)
            except requests.exceptions.SSLError:
                resp = session.request(method, url, headers=req_headers, timeout=timeout, verify=False, **kwargs)
            resp.raise_for_status()
            return resp
        except requests.exceptions.RequestException as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(1.0 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def is_ice_geo_blocked(resp: requests.Response) -> bool:
    """ice.go.kr 해외 IP 차단(/law/main.do 리다이렉트 또는 meta refresh) 여부 판별"""
    if "/law/main.do" in resp.url:
        return True
    body_head = resp.text[:1000]
    if "/law/main.do" in body_head:
        return True
    if re.search(r'http-equiv=["\']?refresh["\']?[^>]*law/main\.do', body_head, re.I):
        return True
    return False


def match_region(structured_location: str, fallback_text: str) -> str | None:
    """대상 지역(남동구, 제물포구/동구, 미추홀구, 연수구) 매칭 및 정규화"""

    def _find_target(text: str) -> str | None:
        if not text:
            return None
        for region in TARGET_REGIONS:
            if region == "동구":
                if re.search(r"(?<![가-힣])동구", text):
                    return "제물포구(구 동구)"
            elif region in text:
                return "제물포구(구 동구)" if region == "제물포구" else region
        return None

    # 1) 구조화된 위치 필드가 명시적으로 자치구/군을 포함하는 경우 우선 판별
    if structured_location:
        matched = _find_target(structured_location)
        if matched:
            return matched
        # 구조화된 위치 필드에 인천의 다른 구/군(예: 부평구, 영종구, 서해구 등)이 명시되어 있으면 제외
        for district in ALL_INCHEON_DISTRICTS:
            if district == "동구":
                continue
            if district in structured_location:
                return None

    # 2) 구조화된 위치 정보가 없거나 광역시 단위인 경우 제목·본문 앞부분에서 판별
    return _find_target(fallback_text)


def strip_school_name_false_positives(text: str) -> str:
    """학교명 내 '과학'(예: 인천진산과학고등학교)으로 인한 교과 오매칭 방지"""
    cleaned = re.sub(r"[가-힣A-Za-z0-9]*과학(?:예술영재)?(?:고등|중|초등)?학교", " ", text)
    cleaned = re.sub(r"[가-힣A-Za-z0-9]*과학고\b", " ", cleaned)
    return cleaned


def match_subjects(subject_source: str) -> list[str]:
    """수학·과학 계열 교과 매칭"""
    cleaned = strip_school_name_false_positives(subject_source)
    return [subj for subj in TARGET_SUBJECTS if subj in cleaned]


def check_one_year_period(title: str, period_raw: str, body_text: str) -> tuple[bool, bool, str]:
    """
    근무기간 1년 계약 여부 판별.
    반환: (is_excluded_short_term, one_year_confirmed, display_period)
    """
    period_check_text = f"{title} {period_raw} {body_text[:1500]}"

    # 202X.03.01 ~ 202Y.02.28(29) 패턴 추출 (점/하이픈/슬래시/한글 날짜 지원)
    full_year_date_pattern = re.compile(
        r"(202\d)\s*[.\-/년]\s*0?3\s*[.\-/월]\s*0?1\s*[.일]?\s*(?:\([^)]*\))?\s*[~\-∼]\s*"
        r"(202\d)\s*[.\-/년]\s*0?2\s*[.\-/월]\s*2[89]\s*[.일]?"
    )
    date_match = full_year_date_pattern.search(period_check_text)

    # '1년 미만 명예퇴직자', '1년 이상 경력' 등 계약기간과 무관한 표현 제외 후 1년 키워드 검사
    sanitized_for_year = re.sub(r"1년\s*(?:미만|이상|이내|경과|후|전)", " ", period_check_text)
    has_one_year = bool(date_match) or bool(
        re.search(
            r"(12개월|1년간|1년\s*계약|\(\s*1년\s*\)|(?:근무|채용|임용|계약)\s*기간[^\n]{0,25}1년|(?<![가-힣0-9])1년(?![가-힣0-9]))",
            sanitized_for_year,
        )
    )

    is_only_short = any(k in period_check_text for k in SHORT_TERM_KEYWORDS) and not has_one_year

    if period_raw:
        display_period = period_raw
    elif date_match:
        display_period = re.sub(r"\s+", " ", date_match.group(0)).strip()
    elif has_one_year:
        display_period = "1년 (본문 확인)"
    else:
        display_period = "첨부파일 확인 필요"

    return is_only_short, has_one_year, display_period


def is_teacher_posting(title: str, full_text: str, require_teacher_keyword: bool = False) -> bool:
    """기간제교사 공고 여부 검증 (비교원 기간제근로자 제외)"""
    if "기간제" not in title and "기간제" not in full_text:
        return False
    has_teacher = any(k in title for k in TEACHER_KEYWORDS) or any(k in full_text[:500] for k in TEACHER_KEYWORDS)
    if any(k in title for k in NON_TEACHER_KEYWORDS) and not has_teacher:
        return False
    if require_teacher_keyword and not has_teacher:
        return False
    return True


def normalize_title_key(title: str) -> str:
    """중복 공고 제거용 제목 정규화 키"""
    return re.sub(r"[^가-힣a-zA-Z0-9]", "", title).lower()


# =============================================================================
# 1차 소스: 인천광역시교육청 (ice.go.kr)
# =============================================================================
def extract_ntt_sn(tag) -> str | None:
    """게시글 링크 또는 onclick 속성에서 게시글 고유번호(nttSn) 추출"""
    href = tag.get("href", "")
    onclick = tag.get("onclick", "")
    data_id = tag.get("data-id", "")

    if data_id and data_id.isdigit():
        return data_id

    if "nttSn=" in href:
        qs = parse_qs(urlparse(href).query)
        if "nttSn" in qs:
            return qs["nttSn"][0]

    match = re.search(r"(?:nttSn[=:'\"\s]+|selectNttInfo\(['\"]?)(\d+)", f"{href} {onclick}")
    return match.group(1) if match else None


def fetch_ice_board_list(session: requests.Session, max_pages: int = 4) -> list[dict]:
    """인천광역시교육청 채용공고 게시판 목록 수집 (해외 IP 차단 감지 포함)"""
    posts = []
    seen_sns = set()

    for page in range(1, max_pages + 1):
        params = {**ICE_BOARD_PARAMS, "currPage": str(page)}
        resp = safe_request(session, "GET", ICE_LIST_URL, referer=ICE_LIST_URL, params=params)
        if is_ice_geo_blocked(resp):
            raise GeoBlockedError(f"ice.go.kr 해외 IP 차단 감지 (/law/main.do 리다이렉트, url={resp.url})")

        soup = BeautifulSoup(resp.text, "html.parser")
        rows = soup.select("table tbody tr")
        if not rows:
            if page == 1:
                raise GeoBlockedError("ice.go.kr 게시글 목록 테이블을 찾을 수 없음 (차단 또는 구조 변경)")
            break

        for row in rows:
            link = row.select_one("a")
            if not link:
                continue

            ntt_sn = extract_ntt_sn(link)
            if not ntt_sn or ntt_sn in seen_sns:
                continue
            seen_sns.add(ntt_sn)

            cols = [c.get_text(" ", strip=True) for c in row.select("td")]
            title = link.get_text(" ", strip=True)
            row_text = " ".join(cols)

            posts.append({
                "ntt_sn": ntt_sn,
                "title": title,
                "row_text": row_text,
                "cols": cols,
                "url": f"{ICE_DETAIL_URL}?mi=10997&bbsId=1981&nttSn={ntt_sn}",
            })

        time.sleep(0.3)

    return posts


def parse_ice_detail_and_filter(session: requests.Session, post: dict) -> dict | None:
    """ice.go.kr 상세 페이지 본문을 파싱하여 지역·교과·1년 계약 조건 검증"""
    if "기간제" not in post["title"] and "기간제" not in post["row_text"]:
        return None

    resp = safe_request(session, "GET", post["url"], referer=ICE_LIST_URL)
    if is_ice_geo_blocked(resp):
        raise GeoBlockedError("ice.go.kr 상세 페이지 조회 중 해외 IP 차단 감지")

    soup = BeautifulSoup(resp.text, "html.parser")

    meta = {}
    for tr in soup.select("table tr"):
        ths = tr.select("th")
        tds = tr.select("td")
        for th, td in zip(ths, tds):
            key = th.get_text(" ", strip=True)
            val = td.get_text(" ", strip=True)
            meta[key] = val

    body_el = soup.select_one(".nttCn, .bd_view_cont, .view_cont, .bbs_view")
    body_text = body_el.get_text(" ", strip=True) if body_el else soup.get_text(" ", strip=True)
    full_text = f"{post['title']} {post['row_text']} {' '.join(meta.values())} {body_text}"

    if not is_teacher_posting(post["title"], full_text, require_teacher_keyword=False):
        return None

    # 1) 지역 매칭 확인
    structured_region = meta.get("기관위치", "") or meta.get("근무지역", "")
    fallback_region = f"{post['title']} {post['row_text']} {body_text[:400]}"
    matched_region = match_region(structured_region, fallback_region)
    if not matched_region:
        return None

    # 2) 수학·과학 교과 매칭 확인
    subject_source = f"{post['title']} {meta.get('채용교과', '')} {meta.get('과목', '')} {body_text[:800]}"
    matched_subjects = match_subjects(subject_source)
    if not matched_subjects:
        return None

    # 3) 근무기간 1년 여부 검증
    period_raw = meta.get("근무기간", "") or meta.get("채용기간", "")
    is_only_short, has_one_year, display_period = check_one_year_period(post["title"], period_raw, body_text)
    if is_only_short:
        return None

    apply_period = meta.get("접수기간", "") or meta.get("모집기간", "공고문 확인")
    reg_date = meta.get("등록일", "") or (post["cols"][-3] if len(post["cols"]) >= 3 else "")
    phone_match = re.search(r"032-\d{3,4}-\d{4}", full_text)
    contact = meta.get("연락처", "") or (phone_match.group(0) if phone_match else "공고문 참조")

    return {
        "ntt_sn": f"ice-{post['ntt_sn']}",
        "source": "인천광역시교육청",
        "org": meta.get("기관명", "") or meta.get("작성자", "인천광역시교육청"),
        "region": matched_region,
        "subjects": ", ".join(dict.fromkeys(matched_subjects)),
        "title": post["title"],
        "period": display_period,
        "one_year_confirmed": has_one_year,
        "apply_period": apply_period,
        "reg_date": reg_date,
        "contact": contact,
        "url": post["url"],
    }


def collect_from_ice(session: requests.Session, max_pages: int = 4) -> list[dict]:
    """1차 소스(ice.go.kr) 전체 수집 파이프라인"""
    raw_posts = fetch_ice_board_list(session, max_pages=max_pages)
    print(f"[ice.go.kr] 목록 {len(raw_posts)}건 수집 완료, 상세 필터링 시작...", flush=True)
    jobs = []
    for post in raw_posts:
        try:
            job = parse_ice_detail_and_filter(session, post)
            if job:
                jobs.append(job)
            time.sleep(0.25)
        except GeoBlockedError:
            raise
        except Exception as exc:
            print(f"[경고][ice.go.kr] 게시글 {post['ntt_sn']} 파싱 실패: {exc}", flush=True)
    print(f"[ice.go.kr] 조건 일치 공고 {len(jobs)}건 추출 완료", flush=True)
    return jobs


# =============================================================================
# 2차 대체 소스 1: 인사혁신처 나라일터 (gojobs.go.kr)
# =============================================================================
def fetch_gojobs_list(session: requests.Session, max_pages: int = 4) -> list[dict]:
    """나라일터 채용정보에서 인천광역시교육청 기간제 공고 목록 수집"""
    posts = []
    seen_sns = set()

    # 세션 쿠키 확보를 위한 초기 접근
    try:
        safe_request(
            session,
            "GET",
            GOJOBS_LIST_URL,
            params={"menuNo": "401", "mngrMenuYn": "N", "selMenuNo": "400"},
            timeout=20,
        )
    except Exception as exc:
        print(f"[경고][나라일터] 초기 세션 확보 실패(계속 진행): {exc}")

    queries = [
        {"searchSelectninsttnm": "인천광역시교육청", "searchKeyword": "기간제", "pages": max_pages},
        {"searchSelectninsttnm": "인천광역시교육청", "searchKeyword": "계약제", "pages": 2},
    ]

    for query in queries:
        for page in range(1, query["pages"] + 1):
            payload = {
                "menuNo": "401",
                "mngrMenuYn": "N",
                "selMenuNo": "400",
                "searchJobsecode": "020",
                "serachAreaClassCd": "28000",
                "searchSelectninsttnm": query["searchSelectninsttnm"],
                "searchKeyword": query["searchKeyword"],
                "pageIndex": str(page),
            }
            resp = safe_request(
                session,
                "POST",
                GOJOBS_LIST_URL,
                referer=f"{GOJOBS_LIST_URL}?menuNo=401&mngrMenuYn=N&selMenuNo=400",
                data=payload,
                timeout=20,
            )
            soup = BeautifulSoup(resp.text, "html.parser")
            rows = soup.select("table tbody tr")
            if not rows:
                break

            added_in_page = 0
            for row in rows:
                link = row.select_one("a")
                if not link:
                    continue
                href = link.get("href", "")
                onclick = link.get("onclick", "")
                match = re.search(r"fn_apmView\(\s*['\"][^'\"]*['\"]\s*,\s*['\"](\d+)['\"]", f"{href} {onclick}")
                if not match:
                    continue
                empmnsn = match.group(1)
                if empmnsn in seen_sns:
                    continue
                seen_sns.add(empmnsn)
                added_in_page += 1

                cols = [c.get_text(" ", strip=True) for c in row.select("td")]
                title = " ".join(link.get_text(" ", strip=True).split())
                org = cols[2] if len(cols) >= 3 else "인천광역시교육청"
                reg_date = cols[3] if len(cols) >= 4 else ""
                end_date = cols[4] if len(cols) >= 5 else ""

                posts.append({
                    "empmnsn": empmnsn,
                    "title": title,
                    "org": org,
                    "reg_date": reg_date,
                    "end_date": end_date,
                    "url": f"{GOJOBS_DETAIL_URL}?menuNo=401&selMenuNo=400&empmnsn={empmnsn}",
                })

            if added_in_page == 0:
                break
            time.sleep(0.3)

    return posts


def parse_gojobs_detail_and_filter(session: requests.Session, post: dict) -> dict | None:
    """나라일터 상세 페이지를 파싱하여 동일 조건(지역·교과·1년 계약) 검증"""
    resp = safe_request(
        session,
        "GET",
        GOJOBS_DETAIL_URL,
        referer=f"{GOJOBS_LIST_URL}?menuNo=401&mngrMenuYn=N&selMenuNo=400",
        params={"menuNo": "401", "selMenuNo": "400", "empmnsn": post["empmnsn"]},
        timeout=20,
    )
    soup = BeautifulSoup(resp.text, "html.parser")

    meta: dict[str, str] = {}
    body_chunks: list[str] = []
    for tr in soup.select("table tr"):
        ths = tr.select("th")
        tds = tr.select("td")
        if ths and tds:
            for th, td in zip(ths, tds):
                key = " ".join(th.get_text(" ", strip=True).split())
                val = " ".join(td.get_text(" ", strip=True).split())
                if key and val and key not in meta:
                    meta[key] = val
        elif tds and not ths:
            for td in tds:
                txt = " ".join(td.get_text(" ", strip=True).split())
                if len(txt) >= 30 and not txt.startswith("기관명:"):
                    body_chunks.append(txt)

    title = meta.get("공고명", "") or post["title"]
    org = meta.get("기관명", "") or post["org"]
    work_area = meta.get("근무지역", "")
    attachments = meta.get("첨부파일", "")
    body_text = "\n".join(dict.fromkeys(body_chunks))
    full_text = f"{title} {org} {work_area} {attachments} {body_text}"

    # 0) 기간제교사 여부 확인
    if not is_teacher_posting(title, full_text, require_teacher_keyword=True):
        return None

    # 1) 지역 매칭 확인 (구조화된 근무지역 우선)
    matched_region = match_region(work_area, f"{title} {org} {body_text[:400]}")
    if not matched_region:
        return None

    # 2) 수학·과학 교과 매칭 확인 (제목·첨부파일명·본문 앞부분)
    subject_source = f"{title} {attachments} {body_text[:1000]}"
    matched_subjects = match_subjects(subject_source)
    if not matched_subjects:
        return None

    # 3) 근무기간 1년 여부 검증
    period_raw = meta.get("근무기간", "") or meta.get("채용기간", "")
    is_only_short, has_one_year, display_period = check_one_year_period(title, period_raw, f"{attachments} {body_text}")
    if is_only_short:
        return None

    start_dt = meta.get("접수시작일", "")
    end_dt = meta.get("접수마감일", "") or post["end_date"]
    if start_dt and end_dt:
        apply_period = f"{start_dt} ~ {end_dt}"
    elif end_dt:
        apply_period = f"~ {end_dt}"
    else:
        apply_period = "공고문 확인"

    reg_date = meta.get("등록일", "") or post["reg_date"]
    phone_match = re.search(r"032-\d{3,4}-\d{4}", full_text)
    contact = phone_match.group(0) if phone_match else "공고문 참조"

    return {
        "ntt_sn": f"gojobs-{post['empmnsn']}",
        "source": "나라일터",
        "org": org,
        "region": matched_region,
        "subjects": ", ".join(dict.fromkeys(matched_subjects)),
        "title": title,
        "period": display_period,
        "one_year_confirmed": has_one_year,
        "apply_period": apply_period,
        "reg_date": reg_date,
        "contact": contact,
        "url": post["url"],
    }


def collect_from_gojobs(session: requests.Session, max_pages: int = 4) -> tuple[list[dict], set[str]]:
    """2차 대체 소스 1(나라일터) 수집"""
    raw_posts = fetch_gojobs_list(session, max_pages=max_pages)
    jobs: list[dict] = []
    seen_empmnsns: set[str] = {p["empmnsn"] for p in raw_posts}

    for post in raw_posts:
        try:
            job = parse_gojobs_detail_and_filter(session, post)
            if job:
                jobs.append(job)
            time.sleep(0.25)
        except Exception as exc:
            print(f"[경고][나라일터] 공고 {post['empmnsn']} 파싱 실패: {exc}")

    return jobs, seen_empmnsns


# =============================================================================
# 2차 대체 소스 2: 인천일자리플랫폼 (incheon.go.kr/jobs)
# =============================================================================
def fetch_incheon_jobs_list(session: requests.Session, max_pages: int = 2) -> list[dict]:
    """인천일자리플랫폼 공공일자리 게시판에서 기간제교사 공고 목록 수집"""
    posts = []
    seen_sns = set()

    for page in range(1, max_pages + 1):
        params = {
            "page": str(page),
            "pageRows": "30",
            "srchKey": "ABCD",
            "srchSort": "deadline_ASC",
            "srchVal": "기간제",
        }
        resp = safe_request(
            session,
            "GET",
            INCHEON_JOBS_LIST_URL,
            referer=INCHEON_JOBS_LIST_URL,
            params=params,
            timeout=15,
            retries=1,
        )
        soup = BeautifulSoup(resp.text, "html.parser")
        items = soup.select("table tbody tr") or soup.select(".board_list li, .recruit_list li, .list_box li")
        if not items:
            break

        added = 0
        for item in items:
            link = item.select_one("a[href*='rcrut_info_sn']")
            if not link:
                continue
            href = link.get("href", "")
            qs = parse_qs(urlparse(href).query)
            sn = qs.get("rcrut_info_sn", [None])[0]
            if not sn or sn in seen_sns:
                continue
            item_text = " ".join(item.get_text(" ", strip=True).split())
            if "교육청" not in item_text and not any(k in item_text for k in TEACHER_KEYWORDS):
                continue
            seen_sns.add(sn)
            added += 1

            title = " ".join(link.get_text(" ", strip=True).split())
            title = re.sub(r"^새로운\s*글\s*", "", title).strip() or item_text[:120]
            deadline_match = re.search(r"마감일\s*(\d{4}-\d{2}-\d{2})", item_text)
            start_match = re.search(r"시작일\s*(\d{4}-\d{2}-\d{2})", item_text)

            posts.append({
                "rcrut_info_sn": sn,
                "title": title,
                "item_text": item_text,
                "start_date": start_match.group(1) if start_match else "",
                "end_date": deadline_match.group(1) if deadline_match else "",
                "url": f"{INCHEON_JOBS_VIEW_URL}?rcrut_info_sn={sn}",
            })

        if added == 0:
            break
        time.sleep(0.5)

    return posts


def parse_incheon_jobs_detail_and_filter(
    session: requests.Session,
    post: dict,
    seen_gojobs_sns: set[str],
) -> dict | None:
    """인천일자리플랫폼 상세 페이지 파싱 (나라일터 연동 공고는 상세 보강 및 중복 방지)"""
    resp = safe_request(
        session,
        "GET",
        post["url"],
        referer=INCHEON_JOBS_LIST_URL,
        timeout=15,
        retries=1,
    )
    soup = BeautifulSoup(resp.text, "html.parser")

    # 원문 링크가 나라일터(gojobs.go.kr)인 경우 empmnsn 확인하여 중복 방지 또는 원문 상세 활용
    for a in soup.select("a[href]"):
        href = a.get("href", "")
        if "gojobs.go.kr" in href:
            qs = parse_qs(urlparse(href).query)
            empmnsn = qs.get("empmnsn", [None])[0]
            if empmnsn:
                if empmnsn in seen_gojobs_sns:
                    return None
                seen_gojobs_sns.add(empmnsn)
                gojobs_job = parse_gojobs_detail_and_filter(
                    session,
                    {
                        "empmnsn": empmnsn,
                        "title": post["title"],
                        "org": "인천광역시교육청",
                        "reg_date": post["start_date"],
                        "end_date": post["end_date"],
                        "url": f"{GOJOBS_DETAIL_URL}?menuNo=401&selMenuNo=400&empmnsn={empmnsn}",
                    },
                )
                if gojobs_job:
                    gojobs_job["source"] = "인천일자리플랫폼(나라일터)"
                return gojobs_job

    # 인천일자리플랫폼 자체 공고 파싱
    meta: dict[str, str] = {}
    for dl in soup.select("dl"):
        dts = dl.select("dt")
        dds = dl.select("dd")
        for dt, dd in zip(dts, dds):
            k = " ".join(dt.get_text(" ", strip=True).split())
            v = " ".join(dd.get_text(" ", strip=True).split())
            if k and v:
                meta[k] = v

    for tr in soup.select("table tr"):
        for th, td in zip(tr.select("th"), tr.select("td")):
            k = " ".join(th.get_text(" ", strip=True).split())
            v = " ".join(td.get_text(" ", strip=True).split())
            if k and v:
                meta[k] = v

    main_el = soup.select_one("#contents, #content, main, .sub_cont") or soup
    body_text = " ".join(main_el.get_text(" ", strip=True).split())
    title = post["title"]
    full_text = f"{title} {post['item_text']} {' '.join(meta.values())} {body_text}"

    if not is_teacher_posting(title, full_text, require_teacher_keyword=True):
        return None

    structured_region = meta.get("근무지역", "") or meta.get("근무지", "") or meta.get("소재지", "")
    matched_region = match_region(structured_region, f"{title} {post['item_text']} {body_text[:600]}")
    if not matched_region:
        return None

    matched_subjects = match_subjects(f"{title} {body_text[:1000]}")
    if not matched_subjects:
        return None

    period_raw = meta.get("근무기간", "") or meta.get("채용기간", "")
    is_only_short, has_one_year, display_period = check_one_year_period(title, period_raw, body_text)
    if is_only_short:
        return None

    start_dt = meta.get("시작일", "") or post["start_date"]
    end_dt = meta.get("마감일", "") or post["end_date"]
    if start_dt and end_dt:
        apply_period = f"{start_dt} ~ {end_dt}"
    elif end_dt:
        apply_period = f"~ {end_dt}"
    else:
        apply_period = "공고문 확인"

    phone_match = re.search(r"032-\d{3,4}-\d{4}", full_text)
    contact = meta.get("연락처", "") or (phone_match.group(0) if phone_match else "공고문 참조")

    return {
        "ntt_sn": f"incheonjobs-{post['rcrut_info_sn']}",
        "source": "인천일자리플랫폼",
        "org": meta.get("기관명", "") or "인천광역시교육청",
        "region": matched_region,
        "subjects": ", ".join(dict.fromkeys(matched_subjects)),
        "title": title,
        "period": display_period,
        "one_year_confirmed": has_one_year,
        "apply_period": apply_period,
        "reg_date": start_dt or end_dt,
        "contact": contact,
        "url": urljoin(INCHEON_JOBS_BASE_URL, post["url"]),
    }


def collect_from_incheon_jobs(
    session: requests.Session,
    seen_gojobs_sns: set[str],
    max_pages: int = 2,
) -> list[dict]:
    """2차 대체 소스 2(인천일자리플랫폼) 수집"""
    raw_posts = fetch_incheon_jobs_list(session, max_pages=max_pages)
    jobs: list[dict] = []

    for post in raw_posts:
        try:
            job = parse_incheon_jobs_detail_and_filter(session, post, seen_gojobs_sns)
            if job:
                jobs.append(job)
            time.sleep(0.5)
        except Exception as exc:
            print(f"[경고][인천일자리플랫폼] 공고 {post['rcrut_info_sn']} 파싱 실패: {exc}")

    return jobs


# =============================================================================
# HTML 렌더링 및 메인 파이프라인
# =============================================================================
def deduplicate_jobs(jobs: list[dict]) -> list[dict]:
    """제목 정규화 키 기준 중복 공고 제거 및 최신 등록일순 정렬"""
    deduped: list[dict] = []
    seen_keys: set[str] = set()

    for job in jobs:
        key = normalize_title_key(job["title"])
        if key in seen_keys:
            continue
        seen_keys.add(key)
        deduped.append(job)

    deduped.sort(key=lambda j: (j.get("reg_date") or "", j.get("ntt_sn") or ""), reverse=True)
    return deduped


def render_html(
    jobs: list[dict],
    updated_at: str,
    source_summary: str,
    ice_blocked: bool,
) -> str:
    """GitHub Pages용 반응형 HTML 대시보드 생성"""
    region_counts = {
        "남동구": sum(1 for j in jobs if j["region"] == "남동구"),
        "제물포구(구 동구)": sum(1 for j in jobs if j["region"] == "제물포구(구 동구)"),
        "미추홀구": sum(1 for j in jobs if j["region"] == "미추홀구"),
        "연수구": sum(1 for j in jobs if j["region"] == "연수구"),
    }

    cards_html = []
    for job in jobs:
        badge_class = "badge-ok" if job["one_year_confirmed"] else "badge-warn"
        badge_text = "1년 계약 확인" if job["one_year_confirmed"] else "기간 첨부파일 확인"
        source_label = job.get("source", "인천광역시교육청")
        org_label = job.get("org", "")
        org_html = f'<p class="card-org">{html.escape(org_label)}</p>' if org_label else ""
        cards_html.append(f"""
        <article class="card" data-region="{html.escape(job['region'])}" data-subjects="{html.escape(job['subjects'])}">
          <div class="card-top">
            <span class="tag region">{html.escape(job['region'])}</span>
            <span class="tag subject">{html.escape(job['subjects'])}</span>
            <span class="tag {badge_class}">{badge_text}</span>
            <span class="tag source">{html.escape(source_label)}</span>
          </div>
          <h2 class="card-title">
            <a href="{html.escape(job['url'])}" target="_blank" rel="noopener noreferrer">{html.escape(job['title'])}</a>
          </h2>
          {org_html}
          <dl class="meta">
            <div><dt>근무기간</dt><dd>{html.escape(job['period'])}</dd></div>
            <div><dt>접수기간</dt><dd>{html.escape(job['apply_period'])}</dd></div>
            <div><dt>문의처</dt><dd>{html.escape(job['contact'])}</dd></div>
            <div><dt>등록일</dt><dd>{html.escape(job['reg_date'])}</dd></div>
          </dl>
        </article>
        """)

    cards_block = "\n".join(cards_html) if cards_html else '<p class="empty">조건에 일치하는 최신 공고가 없습니다.</p>'

    notice_banner = ""
    if ice_blocked:
        notice_banner = (
            '<div class="notice">'
            "<strong>수집 출처 자동 전환 안내:</strong> "
            "해외 IP 환경에서 인천광역시교육청(ice.go.kr) 직접 접속이 차단(/law/main.do 리다이렉트)되어 "
            f"<strong>{html.escape(source_summary)}</strong>에서 동일 조건으로 자동 수집했습니다."
            "</div>"
        )

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>인천 기간제교사 채용 알리미 (수학·과학 / 1년)</title>
  <style>
    :root {{
      --bg: #f8fafc; --card: #ffffff; --text: #0f172a; --muted: #475569;
      --border: #e2e8f0; --primary: #2563eb; --primary-soft: #eff6ff;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Pretendard", "Malgun Gothic", sans-serif;
      background: var(--bg); color: var(--text); line-height: 1.5;
    }}
    .container {{ max-width: 960px; margin: 0 auto; padding: 24px 16px 48px; }}
    header {{ margin-bottom: 16px; }}
    h1 {{ font-size: 1.5rem; margin: 0 0 6px; }}
    .subtitle {{ color: var(--muted); font-size: 0.9rem; margin: 0; }}
    .notice {{
      margin: 14px 0 0; padding: 10px 14px; border-radius: 10px;
      background: #eff6ff; border: 1px solid #bfdbfe; color: #1e3a8a; font-size: 0.85rem;
    }}
    .filters {{
      display: flex; flex-wrap: wrap; gap: 8px; margin: 18px 0;
      padding: 12px; background: var(--card); border: 1px solid var(--border); border-radius: 12px;
    }}
    button.filter-btn {{
      border: 1px solid var(--border); background: #fff; color: var(--text);
      padding: 6px 12px; border-radius: 999px; font-size: 0.85rem; cursor: pointer;
    }}
    button.filter-btn.active {{ background: var(--primary); color: #fff; border-color: var(--primary); }}
    .grid {{ display: grid; gap: 14px; }}
    .card {{
      background: var(--card); border: 1px solid var(--border); border-radius: 12px;
      padding: 16px 18px; transition: box-shadow 0.15s ease;
    }}
    .card:hover {{ box-shadow: 0 4px 14px rgba(15, 23, 42, 0.06); }}
    .card-top {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }}
    .tag {{ font-size: 0.78rem; font-weight: 600; padding: 3px 9px; border-radius: 6px; }}
    .tag.region {{ background: var(--primary-soft); color: var(--primary); }}
    .tag.subject {{ background: #f1f5f9; color: #1e293b; }}
    .tag.badge-ok {{ background: #dcfce7; color: #166534; }}
    .tag.badge-warn {{ background: #fef3c7; color: #92400e; }}
    .tag.source {{ background: #f3e8ff; color: #6b21a8; margin-left: auto; }}
    .card-title {{ font-size: 1.05rem; margin: 0 0 6px; }}
    .card-title a {{ color: var(--text); text-decoration: none; }}
    .card-title a:hover {{ color: var(--primary); text-decoration: underline; }}
    .card-org {{ margin: 0 0 10px; color: var(--muted); font-size: 0.85rem; }}
    .meta {{
      display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
      gap: 6px 16px; margin: 0; font-size: 0.88rem;
    }}
    .meta div {{ display: flex; gap: 6px; }}
    .meta dt {{ color: var(--muted); font-weight: 600; min-width: 58px; }}
    .meta dd {{ margin: 0; }}
    .empty {{ text-align: center; color: var(--muted); padding: 40px 0; }}
    @media (max-width: 600px) {{
      .tag.source {{ margin-left: 0; }}
    }}
  </style>
</head>
<body>
  <div class="container">
    <header>
      <h1>인천 수학·과학 기간제교사 채용 공고 (1년)</h1>
      <p class="subtitle">
        대상 지역: 남동구 · 제물포구(구 동구) · 미추홀구 · 연수구 |
        수집 출처: <strong>{html.escape(source_summary)}</strong> |
        마지막 갱신: <strong>{updated_at} (KST)</strong>
      </p>
      {notice_banner}
    </header>

    <div class="filters" id="regionFilters">
      <button class="filter-btn active" data-region="ALL">전체 지역 ({len(jobs)})</button>
      <button class="filter-btn" data-region="남동구">남동구 ({region_counts['남동구']})</button>
      <button class="filter-btn" data-region="제물포구(구 동구)">제물포구(구 동구) ({region_counts['제물포구(구 동구)']})</button>
      <button class="filter-btn" data-region="미추홀구">미추홀구 ({region_counts['미추홀구']})</button>
      <button class="filter-btn" data-region="연수구">연수구 ({region_counts['연수구']})</button>
    </div>

    <main class="grid" id="jobList">
      {cards_block}
      <p class="empty" id="filterEmpty" style="display:none;">선택한 지역에 해당하는 최신 공고가 없습니다.</p>
    </main>
  </div>

  <script>
    const buttons = document.querySelectorAll('#regionFilters .filter-btn');
    const cards = document.querySelectorAll('#jobList .card');
    const filterEmpty = document.getElementById('filterEmpty');
    buttons.forEach(btn => {{
      btn.addEventListener('click', () => {{
        buttons.forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        const target = btn.dataset.region;
        let visibleCount = 0;
        cards.forEach(card => {{
          const show = (target === 'ALL' || card.dataset.region === target);
          card.style.display = show ? '' : 'none';
          if (show) visibleCount++;
        }});
        if (filterEmpty && cards.length > 0) {{
          filterEmpty.style.display = visibleCount === 0 ? '' : 'none';
        }}
      }});
    }});
  </script>
</body>
</html>
"""


def main():
    kst_now = datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d %H:%M")
    session = requests.Session()

    filtered_jobs: list[dict] = []
    ice_blocked = False
    used_sources: list[str] = []
    source_status: dict[str, str] = {}

    # 1차 시도: 인천광역시교육청(ice.go.kr) 직접 수집
    try:
        print("[1차 시도] 인천광역시교육청(ice.go.kr) 채용공고 수집 시작...")
        filtered_jobs = collect_from_ice(session, max_pages=4)
        used_sources.append("인천광역시교육청(ice.go.kr)")
        source_status["ice.go.kr"] = f"ok ({len(filtered_jobs)}건)"
    except (GeoBlockedError, requests.exceptions.RequestException) as exc:
        ice_blocked = True
        source_status["ice.go.kr"] = f"blocked/error: {exc}"
        print(f"[안내] ice.go.kr 직접 수집 불가({exc}) -> 대체 소스(나라일터·인천일자리플랫폼)로 자동 전환합니다.")

        seen_gojobs_sns: set[str] = set()

        # 2차 대체 소스 1: 인사혁신처 나라일터(gojobs.go.kr)
        try:
            print("[대체 1] 인사혁신처 나라일터(gojobs.go.kr) 수집 시작...")
            gojobs_jobs, seen_gojobs_sns = collect_from_gojobs(session, max_pages=4)
            filtered_jobs.extend(gojobs_jobs)
            used_sources.append("인사혁신처 나라일터(gojobs.go.kr)")
            source_status["gojobs.go.kr"] = f"ok ({len(gojobs_jobs)}건)"
        except Exception as gojobs_exc:
            source_status["gojobs.go.kr"] = f"error: {gojobs_exc}"
            print(f"[경고] 나라일터 수집 실패: {gojobs_exc}")

        # 2차 대체 소스 2: 인천일자리플랫폼(incheon.go.kr/jobs)
        try:
            print("[대체 2] 인천일자리플랫폼(incheon.go.kr/jobs) 수집 시작...")
            incheon_jobs = collect_from_incheon_jobs(session, seen_gojobs_sns, max_pages=2)
            filtered_jobs.extend(incheon_jobs)
            used_sources.append("인천일자리플랫폼(incheon.go.kr/jobs)")
            source_status["incheon.go.kr/jobs"] = f"ok ({len(incheon_jobs)}건)"
        except Exception as inc_exc:
            source_status["incheon.go.kr/jobs"] = f"error: {inc_exc}"
            print(f"[경고] 인천일자리플랫폼 수집 실패: {inc_exc}")

    filtered_jobs = deduplicate_jobs(filtered_jobs)
    source_summary = " · ".join(used_sources) if used_sources else "수집 출처 없음"

    payload = {
        "updated_at": kst_now,
        "source_mode": "fallback" if ice_blocked else "ice",
        "ice_blocked": ice_blocked,
        "sources": used_sources,
        "source_status": source_status,
        "count": len(filtered_jobs),
        "jobs": filtered_jobs,
    }

    with open("jobs.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    html_content = render_html(filtered_jobs, kst_now, source_summary, ice_blocked)
    with open("index.html", "w", encoding="utf-8") as f:
        f.write(html_content)

    print(f"[{kst_now}] 수집 완료 ({source_summary}): 총 {len(filtered_jobs)}건 반영")


if __name__ == "__main__":
    main()
