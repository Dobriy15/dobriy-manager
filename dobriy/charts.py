import io
from datetime import datetime

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.axes import Axes  # noqa: E402
from matplotlib.ticker import MaxNLocator  # noqa: E402

SURFACE = "#ffffff"
TEXT = "#191919"
MUTED = "#666666"
GRID = "#e6e6e6"
BLUE = "#257de0"
ORANGE = "#f47230"
AQUA = "#00b894"


def _style(ax: Axes, title: str) -> None:
    ax.set_facecolor(SURFACE)
    ax.set_title(title, loc="left", fontsize=12, color=TEXT, fontweight="bold", pad=10)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=MUTED, labelsize=8, length=0)
    ax.yaxis.set_major_locator(MaxNLocator(nbins=5, integer=True))
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def _day_labels(days: list[str]) -> list[str]:
    return [datetime.strptime(day, "%Y-%m-%d").strftime("%d.%m") for day in days]


def _sparse_ticks(ax: Axes, labels: list[str]) -> None:
    step = max(1, len(labels) // 10)
    positions = list(range(0, len(labels), step))
    ax.set_xticks(positions, [labels[i] for i in positions])


def _hours(ax: Axes, values: list[int], title: str, color: str) -> None:
    _style(ax, title)
    ax.bar(range(24), values, color=color, width=0.7)
    ax.set_xticks(range(0, 24, 3), [f"{hour:02d}:00" for hour in range(0, 24, 3)])
    if any(values):
        peak = max(range(24), key=values.__getitem__)
        ax.annotate(
            f"{peak:02d}:00",
            (peak, values[peak]),
            textcoords="offset points",
            xytext=(0, 4),
            ha="center",
            fontsize=8,
            color=TEXT,
        )


def _render(figure) -> bytes:
    buffer = io.BytesIO()
    figure.savefig(buffer, format="png", dpi=150, facecolor=SURFACE, bbox_inches="tight")
    plt.close(figure)
    return buffer.getvalue()


def _legend(ax: Axes) -> None:
    ax.legend(
        loc="lower right",
        bbox_to_anchor=(1, 1.0),
        frameon=False,
        fontsize=8,
        labelcolor=TEXT,
        ncol=3,
        borderaxespad=0.6,
    )


def channel_chart(title: str, labels: dict[str, str], daily: dict[str, list], hours: list[int]) -> bytes:
    figure, (top, middle, bottom) = plt.subplots(3, 1, figsize=(8, 9), gridspec_kw={"hspace": 0.55})
    figure.patch.set_facecolor(SURFACE)
    figure.suptitle(title, x=0.125, ha="left", fontsize=14, color=TEXT, fontweight="bold")
    days = _day_labels(daily["_days"])
    positions = range(len(days))

    _style(top, labels["requests"])
    top.bar(positions, daily["join"], color=BLUE, width=0.7, label=labels["join"])
    top.plot(positions, daily["left"], color=ORANGE, linewidth=2, label=labels["left"])
    _sparse_ticks(top, days)
    _legend(top)

    _style(middle, labels["growth"])
    growth, total = [], 0
    for approved, left in zip(daily["approved"], daily["left"], strict=True):
        total += approved - left
        growth.append(total)
    middle.plot(positions, growth, color=AQUA, linewidth=2)
    middle.fill_between(positions, growth, color=AQUA, alpha=0.12)
    middle.axhline(0, color=GRID, linewidth=1)
    if growth:
        middle.annotate(
            f"{growth[-1]:+d}",
            (len(growth) - 1, growth[-1]),
            textcoords="offset points",
            xytext=(4, 0),
            va="center",
            fontsize=9,
            color=TEXT,
        )
    _sparse_ticks(middle, days)

    _hours(bottom, hours, labels["hours"], BLUE)
    return _render(figure)


def chat_chart(
    title: str, labels: dict[str, str], daily: dict[str, list], active: list[int], hours: list[int]
) -> bytes:
    figure, (top, middle, bottom) = plt.subplots(3, 1, figsize=(8, 9), gridspec_kw={"hspace": 0.55})
    figure.patch.set_facecolor(SURFACE)
    figure.suptitle(title, x=0.125, ha="left", fontsize=14, color=TEXT, fontweight="bold")
    days = _day_labels(daily["_days"])
    positions = range(len(days))

    _style(top, labels["messages"])
    top.bar(positions, daily["grp_msg"], color=BLUE, width=0.7)
    _sparse_ticks(top, days)

    _style(middle, labels["active"])
    middle.plot(positions, active, color=AQUA, linewidth=2)
    middle.fill_between(positions, active, color=AQUA, alpha=0.12)
    _sparse_ticks(middle, days)

    _hours(bottom, hours, labels["hours"], BLUE)
    return _render(figure)
