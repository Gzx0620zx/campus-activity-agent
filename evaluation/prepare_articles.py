import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from uuid import uuid4


def save_json(path, value):
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

def clean_article(source):
    """
    从保存的网页文本中提取正文。

    兼容不同学院的标题、日期、阅读控件和页脚格式。
    只截取原文，不改写内容；边界不明确时保留待检查。
    """
    text = source.get("text") or ""
    raw_title = (source.get("title_from_search") or "").strip()

    if not isinstance(text, str) or not text.strip() or not raw_title:
        raise ValueError("缺少原文或文章标题")

    # 部分搜索结果把列表日期、摘要、查看详情一起作为标题。
    # 这里只生成标题匹配候选，不改写保存的原始资料。
    titles = []

    for value in (raw_title, source.get("html_title") or ""):
        value = value.strip()

        # 例如：052025-12 材料科学与工程学院开展……
        value = re.sub(
            r"^\d{1,2}20\d{2}-\d{1,2}\s+",
            "",
            value
        )

        # 去掉标题后面附带的完整日期和列表摘要。
        value = re.split(
            r"\s+20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}(?:\s|$)",
            value,
            maxsplit=1
        )[0]

        # 去掉浏览器标题末尾的网站名称。
        value = re.sub(
            r"(?:_|\s+[–—-]\s+)[^_]{0,60}学院$",
            "",
            value
        ).strip()

        if len(value) >= 8 and value not in titles:
            titles.append(value)

    date_value = (
        r"\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?"
        r"(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?"
    )

    labelled_date = re.compile(
        r"(?:发布日期|发布时间|发表时间|发布于|日期|时间)"
        r"\s*[:：]\s*" + date_value
    )

    # 兼容材料学院等“标题后直接显示日期”的页面。
    bare_date = re.compile(r"[\s|｜]*" + date_value)

    candidates = []

    for title in titles:
        title_pattern = r"\s*".join(
            re.escape(char)
            for char in title
            if not char.isspace()
        )

        for heading in re.finditer(title_pattern, text):
            nearby = text[heading.end():heading.end() + 300]

            publication = labelled_date.search(nearby)

            if publication is None:
                publication = bare_date.match(nearby)

            if publication is None:
                continue

            # 不跨越正文句子去寻找日期，避免误删正文。
            before_date = nearby[:publication.start()]

            if re.search(r"[。！？]", before_date):
                continue

            candidates.append(
                (heading.start(), heading.end() + publication.end())
            )

    if not candidates:
        raise ValueError(
            "未识别到与标题相邻的文章日期，保留原文待检查"
        )

    # 同一标题可能同时出现在浏览器标题和正文标题中。
    heading_start, start = max(candidates)

    # 删除紧跟文章日期的页面控件及短元数据。
    # 数字只有独立出现时才作为浏览次数处理，
    # 避免把正文“9月15日”中的“9”删掉。
    controls = re.compile(
        r"[\s|｜]*(?:"
        r"(?:浏览次数|阅读次数|访问量|浏览量|"
        r"点击次数|点击量|点击数|浏览)"
        r"\s*[:：]?\s*"
        r"(?:\d+(?=\s|[|｜]|$))?"
        r"(?:\s*次(?=\s|$))?"
        r"|由\s*[:：]\s*[^\s|｜]{1,40}发布"
        r"|作者\s*[:：]\s*[^\s|｜]{1,40}"
        r"|(?:字号|字体(?:大小)?)\s*[:：]?\s*"
        r"(?:(?:【|\[)?\s*[大中小]\s*(?:】|\])?\s*){1,3}"
        r")[\s|｜]*"
    )

    while True:
        match = controls.match(text, start)

        if match is None:
            break

        start = match.end()

    start += len(
        re.match(r"[\s|｜]*", text[start:]).group()
    )

    remainder = text[start:]

    # 不强制所有学院都使用“（审核 姓名）”结尾。
    boundaries = [
        (
            r"[（(][^（）()\r\n]{0,100}"
            r"(?:审核人?|审稿|[一二三]审|审\s*[:：])"
            r"[^（）()\r\n]{0,100}[）)]"
        ),
        r"(?:^|\s)(?:上一条|下一条|上一篇|下一篇)\s*[:：]",
        r"(?:^|\s)(?:常用链接|友情链接)\s*[:：>＞\s]",
        r"(?:^|\s)链接\s*[>＞]",
        r"(?:^|\s)版权所有\s*[:：©]",
        r"(?:^|\s)联系我们\s+(?:通信地址|地址|电话)",
        r"(?:^|\s)[^\s。！？；]{2,40}学院\s+地址\s*[:：]",
    ]

    ends = []

    for pattern in boundaries:
        match = re.search(pattern, remainder)

        if match:
            ends.append(match.start())

    if ends:
        end = start + min(ends)

    else:
        # 某些读取结果已经只有文章，没有导航和页脚。
        # 仅在标题前没有复杂导航、结尾完整时使用剩余文本。
        prefix = text[:heading_start].strip()
        html_title = (source.get("html_title") or "").strip()

        if prefix and prefix != html_title:
            raise ValueError(
                "未确认正文终点，保留原文待检查"
            )

        if not remainder.rstrip().endswith(
            tuple("。！？.!?）)”’」』")
        ):
            raise ValueError(
                "文章末尾不完整，保留原文待检查"
            )

        end = len(text)

    clean_text = text[start:end].strip()

    if len(clean_text) < 80:
        raise ValueError(
            "清理后正文不足80字，保留原文待检查"
        )

    if clean_text not in text:
        raise ValueError(
            "清理结果不是保存原文中的连续片段"
        )

    return clean_text

def main():
    parser = argparse.ArgumentParser(
        description="清理已保存的校园活动文章，不联网、不调用模型"
    )
    parser.add_argument(
        "--run-dir",
        required=True,
        type=Path,
        help="包含 sources.json 的运行目录"
    )
    args = parser.parse_args()

    run_dir = args.run_dir.expanduser().resolve()
    source_file = run_dir / "sources.json"

    if not source_file.is_file():
        raise ValueError(f"找不到文件：{source_file}")

    sources = json.loads(
        source_file.read_text(encoding="utf-8-sig")
    )

    if not isinstance(sources, list):
        raise ValueError("sources.json 应为文章列表")

    if not sources:
        raise ValueError("没有文章可以清理，请先检查搜索结果")

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = run_dir / (
        f"article_preparation_{stamp}_{uuid4().hex[:6]}"
    )
    output_dir.mkdir(exist_ok=False)

    prepared = []
    summary = [
        "# 正文清理检查",
        "",
        f"输入文章数：{len(sources)}",
        "",
        "清理成功仅表示识别到正文边界，不代表已完成案例评估。",
        ""
    ]

    for index, source in enumerate(sources, 1):
        row = dict(source)
        title = source.get("title_from_search", "未提供标题")

        try:
            clean_text = clean_article(source)

            text_name = f"article_{index:03d}.txt"
            (output_dir / text_name).write_text(
                clean_text,
                encoding="utf-8"
            )

            row.update({
                "cleaning_status": "success",
                "clean_text": clean_text,
                "clean_text_file": text_name,
                "cleaning_error": None
            })

            summary.extend([
                f"## 文章 {index}：{title}",
                "",
                f"- 来源：{source.get('url', '')}",
                f"- 清理前字符数：{len(source.get('text', ''))}",
                f"- 清理后字符数：{len(clean_text)}",
                "- 状态：清理成功，仍需对照原文抽查",
                "",
                clean_text,
                ""
            ])

        except ValueError as exc:
            row.update({
                "cleaning_status": "needs_review",
                "clean_text": None,
                "clean_text_file": None,
                "cleaning_error": str(exc)
            })

            summary.extend([
                f"## 文章 {index}：{title}",
                "",
                f"- 状态：待人工检查，原因：{exc}",
                ""
            ])

        prepared.append(row)

    success_count = sum(
        row["cleaning_status"] == "success"
        for row in prepared
    )

    save_json(output_dir / "prepared_sources.json", prepared)

    save_json(output_dir / "preparation_result.json", {
        "source_file": str(source_file),
        "article_count": len(prepared),
        "cleaned_count": success_count,
        "needs_review_count": len(prepared) - success_count
    })

    (output_dir / "正文清理检查.md").write_text(
        "\n".join(summary),
        encoding="utf-8"
    )

    print(f"输入文章：{len(prepared)}")
    print(f"清理成功：{success_count}")
    print(f"待人工检查：{len(prepared) - success_count}")
    print(f"输出目录：{output_dir}")


if __name__ == "__main__":
    main()