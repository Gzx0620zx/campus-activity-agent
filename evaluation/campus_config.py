import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    search_provider: str = "bing_rss"
    results_per_query: int = 4
    tavily_api_key: str = field(default="", repr=False)

    @classmethod
    def from_env(cls):
        # 只读取本项目的配置名称。
        key = os.getenv("CAMPUS_TAVILY_API_KEY", "").strip()

        default_provider = "tavily" if key else "bing_rss"
        provider = os.getenv(
            "CAMPUS_SEARCH_PROVIDER",
            default_provider
        ).strip()

        if provider not in {"bing_rss", "tavily"}:
            raise ValueError(
                "CAMPUS_SEARCH_PROVIDER 只能是 bing_rss 或 tavily"
            )

        count = int(
            os.getenv("CAMPUS_SEARCH_RESULTS_PER_QUERY", "4")
        )

        if not 1 <= count <= 8:
            raise ValueError(
                "CAMPUS_SEARCH_RESULTS_PER_QUERY 必须为1至8"
            )

        if provider == "tavily" and not key:
            raise ValueError(
                "使用 Tavily 时需要配置 CAMPUS_TAVILY_API_KEY"
            )

        return cls(
            search_provider=provider,
            results_per_query=count,
            tavily_api_key=key
        )