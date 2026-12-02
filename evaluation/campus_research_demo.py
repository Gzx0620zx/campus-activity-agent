import argparse
import hashlib
import json
import re
import sys
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit
from uuid import uuid4
from dataclasses import replace

from campus_config import Settings
from campus_tools.web_search import WebSearch

from scope_router import build_scope
# 不生成 Python 导入缓存。
sys.dont_write_bytecode = True

from campus_tools.http_client import HttpClient
from campus_tools.page_reader import PageReader


ROOT = Path(__file__).resolve().parent



def save_json(path, value):
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


class SearchLinkParser(HTMLParser):
    """提取搜索结果页中的文章链接和标题。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.current_href = None
        self.current_text = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.current_href = dict(attrs).get("href")
            self.current_text = []

    def handle_data(self, data):
        if self.current_href is not None:
            self.current_text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.current_href is not None:
            title = re.sub(
                r"\s+", " ", "".join(self.current_text)
            ).strip()

            self.links.append({
                "href": self.current_href,
                "title": title
            })

            self.current_href = None
            self.current_text = []


def load_requirement(path):
    path = Path(path).expanduser().resolve()
    requirement = json.loads(
        path.read_text(encoding="utf-8-sig")
    )

    if not isinstance(requirement.get("request_text"), str):
        raise ValueError("需求文件缺少 request_text")

    keywords = requirement.get("search_keywords")
    if (
        not isinstance(keywords, list)
        or not keywords
        or any(not isinstance(k, str) or not k.strip()
               for k in keywords)
    ):
        raise ValueError("search_keywords 必须是非空文字列表")

    limit = requirement.get("max_articles", 4)
    if type(limit) is not int or not 1 <= limit <= 8:
        raise ValueError("max_articles 必须是1至8的整数")

    return requirement


def find_articles(
    requirement, http, reader, run_dir, scope
):
    candidates = {}
    search_records = []

    unit_name = scope["target_unit"]
    aliases = scope["unit_aliases"]

    for site in scope["sites"]:
        home = urlsplit(site["home_url"])

        for keyword in requirement["search_keywords"]:
            record = {
                "site": site["name"],
                "keyword": keyword
            }

            print(f"正在搜索：{site['name']} / {keyword}")

            try:
                if site["search_url"] and site["site_id"]:
                    search_url = (
                        site["search_url"]
                        + "?"
                        + urlencode({
                            "siteID": site["site_id"],
                            "query": keyword
                        })
                    )

                    response = http.get(
                        search_url,
                        before_request=reader._allowed
                    )

                    parser = SearchLinkParser()
                    parser.feed(response.text())

                    found = [
                        {
                            "title": link["title"],
                            "url": urljoin(
                                response.url, link["href"]
                            )
                        }
                        for link in parser.links
                    ]

                    record["method"] = "official_site_search"
                    record["search_url"] = search_url

                else:
                    settings = Settings.from_env()
                    provider = settings.search_provider

                    search = WebSearch(
                        replace(
                            settings,
                            search_provider=provider
                        ),
                        http
                    )

                    # 学院官网可能位于独立域名，也可能位于子目录。
                    directory = home.path.rsplit("/", 1)[0]
                    site_scope = home.netloc + directory

                    query = (
                        f"site:{site_scope} "
                        f"{unit_name or '聊城大学'} {keyword}"
                    )

                    hits = search.search(query)

                    found = [
                        {"title": hit.title, "url": hit.url}
                        for hit in hits
                    ]

                    record["method"] = provider
                    record["query"] = query

                accepted = []

                for article in found:
                    title = article["title"]
                    url = article["url"]
                    parts = urlsplit(url)

                    if parts.scheme not in {"http", "https"}:
                        continue

                    # 只接受当前网站的链接，不跳到其他学院域名。
                    if parts.hostname != home.hostname:
                        continue

                    # 学院若位于子目录，还要限制目录范围。
                    if site["name"] == unit_name:
                        directory = home.path.rsplit("/", 1)[0]
                        prefix = directory.rstrip("/") + "/"

                        if (
                            directory
                            and parts.path != directory
                            and not parts.path.startswith(prefix)
                        ):
                            continue

                    if not parts.path.endswith((".htm", ".html")):
                        continue

                    if not any(
                        word in title
                        for word in requirement["search_keywords"]
                    ):
                        continue

                    # 学校、团委范围较大，首版要求标题明确关联目标学院。
                    if (
                        unit_name
                        and site["name"] != unit_name
                        and not any(alias in title for alias in aliases)
                    ):
                        continue

                    candidate = {
                        "title_from_search": title,
                        "url": url,
                        "discovered_at": record.get(
                            "search_url",
                            record.get("query", "")
                        ),
                        "source_site": site["name"]
                    }

                    candidates.setdefault(url, candidate)
                    accepted.append(candidate)

                record["status"] = (
                    "success" if accepted else "no_matching_links"
                )
                record["articles"] = accepted

            except Exception as exc:
                record["status"] = "failed"
                record["error_type"] = type(exc).__name__
                record["error"] = str(exc)
                print(f"搜索失败：{site['name']} / {keyword}")

            search_records.append(record)

    save_json(
        run_dir / "search_records.json",
        search_records
    )

    ordered = list(candidates.values())

    save_json(
        run_dir / "candidate_links.json",
        ordered
    )

    return ordered

def read_articles(candidates, requirement, reader, run_dir):
    sources = []
    failures = []

    raw_dir = run_dir / "raw_sources"
    raw_dir.mkdir()

    # 失败时继续尝试其他候选，最多尝试8个链接。
    for candidate in candidates[:8]:
        if len(sources) >= requirement["max_articles"]:
            break

        url = candidate["url"]
        print(f"正在读取：{candidate['title_from_search']}")

        try:
            page = reader.read(url)

            source_id = (
                "WEB-"
                + hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]
            )

            text_path = raw_dir / f"{source_id}.txt"
            text_path.write_text(page["text"], encoding="utf-8")

            sources.append({
                "source_id": source_id,
                "title_from_search": candidate["title_from_search"],
                "html_title": page["title"],
                "url": page["url"],
                "published_at": page["published_at"],
                "publication_date_basis":
                    page["publication_date_basis"],
                "retrieved_at":
                    datetime.now().astimezone().isoformat(),
                "retrieval_status": "success",
                "text_file": str(text_path.relative_to(run_dir)),
                "text": page["text"],
                "discovered_at": candidate["discovered_at"]
            })

            print("正文读取成功")

        except Exception as exc:
            failures.append({
                "url": url,
                "title_from_search": candidate["title_from_search"],
                "error_type": type(exc).__name__,
                "error": str(exc)
            })
            print("正文读取失败，继续尝试其他文章")

    save_json(run_dir / "sources.json", sources)
    save_json(run_dir / "read_failures.json", failures)

    return sources, failures
def browse_college_articles(
    requirement, scope, http, reader, run_dir
):
    """
    搜索无结果时，从目标学院首页发现相关栏目。
    最多访问6个页面，不访问其他学院。
    """
    college = next(
        (
            site for site in scope["sites"]
            if site["name"] == scope["target_unit"]
        ),
        None
    )

    if college is None:
        return []

    home_url = college["home_url"]
    home = urlsplit(home_url)
    directory = home.path.rsplit("/", 1)[0].rstrip("/")

    def allowed(url):
        parts = urlsplit(url)

        return (
            parts.scheme in {"http", "https"}
            and parts.hostname == home.hostname
            and (
                not directory
                or parts.path == directory
                or parts.path.startswith(directory + "/")
            )
        )

    def before_request(url):
        # 每次请求和跳转都检查学院范围。
        if not allowed(url):
            raise ValueError("栏目跳转超出目标学院范围")

        reader._allowed(url)

    # 这是栏目识别提示，不是写死的文章地址。
    hints = [
        "学风建设",
        "学团工作",
        "学生工作",
        "学生活动",
        "学生动态",
        "实践活动",
        "社团风采"
    ]

    queue = [home_url]
    visited = set()
    found = {}
    records = []

    while queue and len(visited) < 6:
        url = queue.pop(0)

        if url in visited or not allowed(url):
            continue

        visited.add(url)
        record = {"url": url}

        print(f"正在浏览目标学院栏目：{url}")

        try:
            response = http.get(
                url,
                before_request=before_request
            )

            parser = SearchLinkParser()
            parser.feed(response.text())

            navigation = []

            for link in parser.links:
                target = urljoin(
                    response.url,
                    link["href"]
                )
                target = urlsplit(target)._replace(
                    fragment=""
                ).geturl()

                title = link["title"].strip()

                if not allowed(target):
                    continue

                path = urlsplit(target).path.lower()

                is_list = bool(re.search(
                    r"/index[0-9]*\.(?:htm|html)$",
                    path
                ))

                # 从栏目中发现符合活动关键词的文章。
                if (
                    path.endswith((".htm", ".html"))
                    and not is_list
                    and len(title) >= 8
                    and any(
                        keyword in title
                        for keyword in requirement["search_keywords"]
                    )
                ):
                    found.setdefault(target, {
                        "title_from_search": title,
                        "url": target,
                        "discovered_at": response.url,
                        "source_site": college["name"]
                    })

                # 只继续浏览相关栏目，不遍历整个学院。
                for priority, hint in enumerate(hints):
                    if hint in title and len(title) <= 16:
                        navigation.append((priority, target))
                        break

                if (
                    title == "下一页"
                    and re.search(
                        r"/index[0-9]*\.(?:htm|html)$",
                        urlsplit(response.url).path
                    )
                ):
                    navigation.append((len(hints), target))

            for _, target in sorted(navigation):
                if target not in visited and target not in queue:
                    queue.append(target)

            record.update({
                "status": "success",
                "articles_found": len(found)
            })

        except Exception as exc:
            record.update({
                "status": "failed",
                "error_type": type(exc).__name__,
                "error": str(exc)
            })

        records.append(record)

        if len(found) >= requirement["max_articles"]:
            break

    save_json(
        run_dir / "college_browse_log.json",
        records
    )

    return list(found.values())

def main():
    parser = argparse.ArgumentParser(
        description="按指定的本次需求搜索校园活动资料"
    )
    parser.add_argument(
        "--request", required=True, type=Path,
        help="本次需求JSON文件；通常由项目根目录workflow.py传入"
    )
    args = parser.parse_args()
    requirement = load_requirement(args.request)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = (
        ROOT
        / "campus_research_runs"
        / f"{stamp}_{uuid4().hex[:6]}"
    )
    run_dir.mkdir(parents=True, exist_ok=False)

    save_json(run_dir / "original_requirement.json", requirement)

    print("已读取本次需求：")
    print(requirement["request_text"])
    print()

    http = HttpClient(
        timeout=15,
        interval=0.5,
        max_requests=80
    )
    reader = PageReader(http)

    # 先确定允许搜索的范围。
    scope = build_scope(requirement, http, reader)

    save_json(
        run_dir / "search_scope.json",
        scope
    )

    print("本次允许搜索的网站：")
    for site in scope["sites"]:
        print(f"- {site['name']}：{site['home_url']}")

    # 只在这个范围内搜索文章。
    candidates = find_articles(
        requirement,
        http,
        reader,
        run_dir,
        scope
    )
    if not candidates:
        print("常规搜索未找到候选，尝试浏览目标学院相关栏目。")

        candidates = browse_college_articles(
            requirement,
            scope,
            http,
            reader,
            run_dir
        )

        save_json(
            run_dir / "candidate_links.json",
            candidates
        )
    sources, failures = read_articles(
        candidates, requirement, reader, run_dir
    )

    result = {
        "task_id": requirement["task_id"],
        "scope": "官方文章发现与正文读取",
        "status": (
            "sources_collected"
            if sources
            else "no_readable_sources"
        ),
        "candidate_link_count": len(candidates),
        "readable_page_count": len(sources),
        "failed_read_count": len(failures),
        "limitations": [
            "来源网页数量不等于独立活动数量。",
            "正文可能包含导航、页脚和推荐新闻。",
            "已读取网页不等于已完成事实核验或案例提炼。",
            "不能从历史报道推定本次人数、时长或审批已落实。"
        ]
    }

    save_json(run_dir / "result.json", result)

    print()
    print(f"发现候选链接：{len(candidates)}")
    print(f"成功读取正文：{len(sources)}")
    print(f"读取失败：{len(failures)}")
    print(f"结果目录：{run_dir}")


if __name__ == "__main__":
    main()
