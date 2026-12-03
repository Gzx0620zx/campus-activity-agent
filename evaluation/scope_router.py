from difflib import SequenceMatcher
from html.parser import HTMLParser
import time
from unicodedata import normalize as unicode_normalize
from urllib.parse import urljoin, urlsplit


SCHOOL_HOME = "https://www.lcu.edu.cn/"
YOUTH_HOME = "https://youth.lcu.edu.cn/"
OFFICIAL_UNIT_DIRECTORY = (
    "https://www.lcu.edu.cn/zzjg/jxdw/index.htm"
)


# 只保存历史名称、简称和常见写法。
# 当前正式名称由聊大官方目录动态读取。
LEGACY_ALIASES = {
    "政法学院": [
        "政治与公共管理学院",
        "法学院",
        "知识产权学院"
    ],
    "商学院（质量学院）": [
        "商学院",
        "质量学院",
        "鲁商学院"
    ],
    "传媒技术学院": [
        "现代电影产业学院"
    ],
    "数学与系统科学学院": [
        "数学科学学院"
    ],
    "农业与生物学院": [
        "农学与生物学院"
    ],
    "机械与汽车工程学院（精密制造学院）": [
        "机械与汽车工程学院",
        "精密制造学院"
    ],
    "人工智能与计算机学院": [
        "计算机学院",
        "人工智能学院",
        "人工智能与计算机学院"
    ],
    "药学与食品工程学院（哈瓦那学院）": [
        "药学与食品工程学院",
        "哈瓦那学院"
    ],
    "音乐与舞蹈学院": [
        "音乐学院",
        "音舞学院"
    ],
    "美术与设计学院": [
        "美术学院",
        "黄河学研究院"
    ],
    "物理科学与信息工程学院（集成电路学院）": [
        "物理学院",
        "物理科学与信息工程学院",
        "物信学院",
        "集成电路学院"
    ]
}


class SiteParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.href = None
        self.text_parts = []
        self.forms = []
        self.current_form = None

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)

        if tag == "a":
            self.href = data.get("href")
            self.text_parts = []

        if tag == "form":
            self.current_form = {
                "action": data.get("action", ""),
                "inputs": {}
            }

        if tag == "input" and self.current_form is not None:
            name = data.get("name")
            if name:
                self.current_form["inputs"][name] = (
                    data.get("value", "")
                )

    def handle_data(self, data):
        if self.href is not None:
            self.text_parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href is not None:
            title = "".join(self.text_parts)
            self.links.append({
                "href": self.href,
                "title": " ".join(title.split())
            })
            self.href = None
            self.text_parts = []

        if tag == "form" and self.current_form is not None:
            self.forms.append(self.current_form)
            self.current_form = None


def read_site(url, http, reader):
    t0 = time.monotonic()
    print(f"[diag] 站点抓取开始: {url}", flush=True)
    try:
        response = http.get(
            url,
            before_request=reader._allowed
        )
    except Exception as exc:
        print(
            f"[diag] 站点抓取异常: {url} {type(exc).__name__}: {exc} "
            f"用时={time.monotonic() - t0:.2f}s",
            flush=True,
        )
        raise

    parser = SiteParser()
    parser.feed(response.text())
    print(
        f"[diag] 站点抓取完成: {url} 链接数={len(parser.links)} "
        f"用时={time.monotonic() - t0:.2f}s",
        flush=True,
    )

    return response.url, parser


def make_site(name, home_url, parser, verified_from):
    search_url = None
    site_id = None

    for form in parser.forms:
        action = urljoin(home_url, form["action"])
        inputs = form["inputs"]
        action_host = urlsplit(action).hostname
        home_host = urlsplit(home_url).hostname

        if (
            "/cms/web/search/index.jsp" in action
            and inputs.get("siteID")
            and action_host == home_host
        ):
            search_url = action
            site_id = inputs["siteID"]
            break

    return {
        "name": name,
        "home_url": home_url,
        "search_url": search_url,
        "site_id": site_id,
        "verified_from": verified_from
    }


def clean_name(value):
    value = unicode_normalize("NFKC", value or "")
    value = value.replace("聊城大学", "")
    value = value.replace("聊大", "")
    value = value.replace("官方网站", "")
    value = value.replace("官网", "")

    return "".join(
        char for char in value
        if char.isalnum() or "\u4e00" <= char <= "\u9fff"
    ).lower()


def extract_official_units(directory_url, parser):
    units = []
    seen = set()

    for link in parser.links:
        title = " ".join(link["title"].split())
        if not title:
            continue

        if "学院" not in title and "研究院" not in title:
            continue

        url = urljoin(directory_url, link["href"])
        parts = urlsplit(url)

        if parts.scheme not in {"http", "https"}:
            continue

        host = parts.hostname or ""
        if not (
            host == "www.lcu.edu.cn"
            or host.endswith(".lcu.edu.cn")
        ):
            continue

        official_name = title.strip()
        key = clean_name(official_name)

        if key in seen:
            continue

        seen.add(key)
        units.append({
            "official_name": official_name,
            "home_url": url,
            "verified_from": directory_url
        })

    return units

def extract_unit_mentions(text):
    """
    从完整需求中提取可能的学院名称片段。
    例如：
    “假设聊城大学物理学院举办活动”
    会提取出“物理学院”。
    """
    text = clean_name(text)
    mentions = []

    suffixes = ["研究院", "学院"]

    for suffix in suffixes:
        start = 0

        while True:
            index = text.find(suffix, start)

            if index < 0:
                break

            # 向前最多取12个字，避免把整段需求当成学院名称。
            left = max(0, index - 12)
            right = index + len(suffix)

            for begin in range(left, index + 1):
                fragment = text[begin:right]

                # 至少保留两个非通用字符。
                core = fragment.replace("学院", "")
                core = core.replace("研究院", "")

                if len(core) >= 2:
                    mentions.append(fragment)

            start = index + len(suffix)

    # 去重并保留较短、较有辨识度的片段
    result = []
    seen = set()

    for mention in mentions:
        if mention not in seen:
            seen.add(mention)
            result.append(mention)

    return result


def informative_name(value):
    """
    去除“学院、研究院、大学”等通用词，
    只保留用于判断机构差异的核心文字。
    """
    value = clean_name(value)

    for common_word in [
        "研究院",
        "学院",
        "大学",
        "聊城",
        "聊大"
    ]:
        value = value.replace(common_word, "")

    return value


def similarity_score(user_text, phrase):
    """
    比较用户输入中的学院片段和官方学院名称。
    """
    candidate = clean_name(phrase)

    if not candidate:
        return 0.0

    mentions = extract_unit_mentions(user_text)

    # 如果用户输入本身就是简短学院名称，
    # 也加入比较集合。
    short_text = clean_name(user_text)

    if 2 <= len(short_text) <= 20:
        mentions.append(short_text)

    best_score = 0.0

    for mention in mentions:
        mention = clean_name(mention)

        if not mention:
            continue

        # 完整名称或别名直接出现在需求中
        if mention == candidate or mention in candidate:
            best_score = max(best_score, 1.0)

        # 比较去除“学院”等通用词后的核心名称
        mention_core = informative_name(mention)
        candidate_core = informative_name(candidate)

        if (
            mention_core
            and len(mention_core) >= 2
            and mention_core in candidate_core
        ):
            best_score = max(best_score, 0.92)

        # 最后才使用普通字符串相似度
        ratio = SequenceMatcher(
            None,
            mention,
            candidate
        ).ratio()

        best_score = max(best_score, ratio)

    return best_score
def resolve_target_unit(request_text, official_units):
    import re
    text = clean_name(request_text)
    generic = {"", "学院", "研究院", "工程学院", "科学学院", "信息工程学院", "技术学院", "教育学院"}
    if text in generic:
        raise ValueError("目标学院不明确，请填写学院全名或有辨识度的简称。")

    prepared = []
    for unit in official_units:
        official = unit["official_name"]
        names = list(dict.fromkeys([official, *LEGACY_ALIASES.get(official, [])]))
        prepared.append((unit, names))

    exact = [(unit, names, name) for unit, names in prepared for name in names if clean_name(name) == text]
    exact_units = {unit["official_name"] for unit, _, _ in exact}
    if len(exact_units) == 1:
        unit, names, matched = exact[0]
        return {**unit, "matched_name": matched, "confidence": 1.0, "aliases": names}
    if len(exact_units) > 1:
        raise ValueError("学院名称存在歧义，请填写正式名称。")

    matches = []
    for unit, names in prepared:
        for name in names:
            normalized = clean_name(name)
            if normalized not in generic and normalized in text:
                start = text.index(normalized)
                matches.append((start, start + len(normalized), unit, names, name))
    independent = [m for m in matches if not any(other[0] <= m[0] and other[1] >= m[1] and other[1]-other[0] > m[1]-m[0] for other in matches)]
    owners = {m[2]["official_name"] for m in independent}
    if len(owners) > 1:
        raise ValueError("需求包含多个学院，请明确本次唯一的目标学院。")
    if len(owners) == 1:
        _, _, unit, names, matched = max(independent, key=lambda m:m[1]-m[0])
        return {**unit, "matched_name": matched, "confidence": 0.99, "aliases": names}

    # 模糊比较使用完整输入，不再把“工程学院”等后缀当成完整命中。
    cleaned = text
    for prefix in ["假设", "请为", "请给", "目标学院"]:
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix):]
    ending = cleaned.find("学院")
    if ending >= 0:
        cleaned = cleaned[:ending+2]
    if cleaned in generic:
        raise ValueError("目标学院过于笼统，请补充更明确的名称。")
    candidates = []
    for unit, names in prepared:
        best = (0.0, names[0])
        for name in names:
            normalized = clean_name(name)
            core = informative_name(normalized)
            user_core = informative_name(cleaned)
            score = SequenceMatcher(None, cleaned, normalized).ratio()
            if len(user_core) >= 2 and user_core in core and user_core not in {"工程","科学","信息","技术","教育"}:
                score = max(score, 0.90)
            if score > best[0]:
                best = (score, name)
        candidates.append({**unit, "matched_name": best[1], "confidence": round(best[0], 3), "aliases": names})
    candidates.sort(key=lambda x:x["confidence"], reverse=True)
    if not candidates or candidates[0]["confidence"] < 0.78:
        raise ValueError("无法确认目标学院，请填写正式名称或常用简称。")
    if len(candidates)>1 and candidates[0]["confidence"]-candidates[1]["confidence"] < 0.06:
        raise ValueError("学院名称存在歧义，请补充更明确的名称。")
    return candidates[0]



def build_scope(requirement, http, reader):
    request_text = requirement.get("target_unit") or requirement["request_text"]

    school_url, school_parser = read_site(
        SCHOOL_HOME,
        http,
        reader
    )

    youth_url, youth_parser = read_site(
        YOUTH_HOME,
        http,
        reader
    )

    directory_url, directory_parser = read_site(
        OFFICIAL_UNIT_DIRECTORY,
        http,
        reader
    )

    official_units = extract_official_units(
        directory_url,
        directory_parser
    )

    target_unit = resolve_target_unit(
        request_text,
        official_units
    )

    target_url, target_parser = read_site(
        target_unit["home_url"],
        http,
        reader
    )

    sites = [
        make_site(
            "聊城大学官网",
            school_url,
            school_parser,
            "固定学校官方入口"
        ),
        make_site(
            "青春聊大",
            youth_url,
            youth_parser,
            "固定团委官方入口"
        ),
        make_site(
            target_unit["official_name"],
            target_url,
            target_parser,
            target_unit["verified_from"]
        )
    ]

    return {
        "target_unit": target_unit["official_name"],
        "target_unit_input_match": target_unit["matched_name"],
        "target_unit_confidence": target_unit["confidence"],
        "unit_aliases": target_unit["aliases"],
        "official_units_found": official_units,
        "sites": sites,
        "pruning_rule": (
            "只搜索聊城大学官网、青春聊大和匹配到的目标学院；"
            "其他平级学院不进入本次检索。"
        )
    }
