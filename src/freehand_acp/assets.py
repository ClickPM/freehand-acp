"""Brand SVG asset and T3 Code theme CSS snippet for Freehand."""
from __future__ import annotations

import base64
import re

from freehand_acp import DEFAULT_ACCENT_COLOR, DEFAULT_PROVIDER_ID

ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="-41 -11 262 262" role="img" aria-label="Freehand">'
    '<defs>'
    '<radialGradient id="g0" gradientUnits="userSpaceOnUse" cx="7.3" cy="157.8" r="59.1">'
    '<stop offset="0" stop-color="#FFC42E"/><stop offset=".45" stop-color="#FFC42E" stop-opacity=".7"/>'
    '<stop offset="1" stop-color="#FFC42E" stop-opacity="0"/></radialGradient>'
    '<radialGradient id="g1" gradientUnits="userSpaceOnUse" cx="87.1" cy="103.9" r="56.5">'
    '<stop offset="0" stop-color="#FF8A2A"/><stop offset=".45" stop-color="#FF8A2A" stop-opacity=".7"/>'
    '<stop offset="1" stop-color="#FF8A2A" stop-opacity="0"/></radialGradient>'
    '<radialGradient id="g2" gradientUnits="userSpaceOnUse" cx="172.8" cy="134.7" r="56.5">'
    '<stop offset="0" stop-color="#22C3F3"/><stop offset=".45" stop-color="#22C3F3" stop-opacity=".7"/>'
    '<stop offset="1" stop-color="#22C3F3" stop-opacity="0"/></radialGradient>'
    '<radialGradient id="g3" gradientUnits="userSpaceOnUse" cx="76.2" cy="161.4" r="56.5">'
    '<stop offset="0" stop-color="#3A78FF"/><stop offset=".45" stop-color="#3A78FF" stop-opacity=".7"/>'
    '<stop offset="1" stop-color="#3A78FF" stop-opacity="0"/></radialGradient>'
    '<radialGradient id="g4" gradientUnits="userSpaceOnUse" cx="123" cy="28.8" r="59.1">'
    '<stop offset="0" stop-color="#FF8A2A"/><stop offset=".45" stop-color="#FF8A2A" stop-opacity=".7"/>'
    '<stop offset="1" stop-color="#FF8A2A" stop-opacity="0"/></radialGradient>'
    '<radialGradient id="g5" gradientUnits="userSpaceOnUse" cx="97" cy="2.5" r="66.8">'
    '<stop offset="0" stop-color="#FF4A4A"/><stop offset=".45" stop-color="#FF4A4A" stop-opacity=".7"/>'
    '<stop offset="1" stop-color="#FF4A4A" stop-opacity="0"/></radialGradient>'
    '<radialGradient id="g6" gradientUnits="userSpaceOnUse" cx="72.6" cy="56" r="59.1">'
    '<stop offset="0" stop-color="#FF4D8D"/><stop offset=".45" stop-color="#FF4D8D" stop-opacity=".7"/>'
    '<stop offset="1" stop-color="#FF4D8D" stop-opacity="0"/></radialGradient>'
    '<radialGradient id="g7" gradientUnits="userSpaceOnUse" cx="57.7" cy="214.8" r="61.7">'
    '<stop offset="0" stop-color="#7A4DFF"/><stop offset=".45" stop-color="#7A4DFF" stop-opacity=".7"/>'
    '<stop offset="1" stop-color="#7A4DFF" stop-opacity="0"/></radialGradient>'
    '<radialGradient id="g8" gradientUnits="userSpaceOnUse" cx="27.5" cy="236.7" r="66.8">'
    '<stop offset="0" stop-color="#3A78FF"/><stop offset=".45" stop-color="#3A78FF" stop-opacity=".7"/>'
    '<stop offset="1" stop-color="#3A78FF" stop-opacity="0"/></radialGradient>'
    '<clipPath id="c"><path d="M10.1 167.37Q6.14 168.52 2.52 166.53Q-1.11 164.53 -2.25 160.57'
    'Q-3.4 156.6 -1.41 152.98Q0.58 149.36 4.55 148.21Q27.17 141.6 51.02 123.24Q51.86 108.67 52.62 91.19'
    'Q52.71 89.07 52.76 88Q52.8 87 52.89 84.98Q53.8 64.24 54.43 53.86Q54.49 52.81 54.61 50.67'
    'Q55.63 32.59 58.04 24Q62.71 7.45 74.16 -1.48Q84.48 -9.52 97.4 -9.08Q110.56 -8.63 119.97 0.43'
    'Q127.37 7.55 130.91 19Q138.19 42.51 123.19 71.27Q110.88 94.89 88.05 117.33Q87.46 128.81 86.94 136.69'
    'Q86.62 141.51 86.27 146.1Q93.83 143.09 102.1 140.37Q133.49 130.04 171.48 124.77Q175.58 124.21 178.87 126.7'
    'Q182.16 129.2 182.73 133.29Q183.29 137.39 180.8 140.68Q178.3 143.97 174.21 144.54'
    'Q144.04 148.72 118.23 156.28Q99.44 161.79 84.2 168.71Q82.51 184.18 80.33 196.03'
    'Q76.99 214.26 73.02 224.02Q68.2 235.91 59.6 242.9Q49.24 251.32 36.79 250.6Q27.75 250.07 21.33 244.74'
    'Q11.56 236.63 12.05 221.59Q12.44 209.95 18.46 198.04Q25.15 184.78 38.94 173.15Q43.08 169.65 47.76 166.36'
    'Q48.57 158.57 49.33 148.76Q29.33 161.75 10.1 167.37ZM89.5 86.3Q107.69 64.26 112.34 44.43'
    'Q113.85 37.96 113.41 32.6Q112.9 26.41 110.34 20.92Q108.94 17.93 107.1 15.92Q102.83 11.23 99.52 14.06'
    'Q95.52 17.49 92.97 29.67Q91.97 34.45 91.46 44.39Q91.42 45.25 91.39 45.68L91 53.41L90.56 62.36'
    'Q90.21 69.82 89.57 84.76Q89.54 85.53 89.5 86.3ZM43.57 196.34Q37.07 203.82 34.19 211.89'
    'Q32.41 216.87 32.06 220.98Q31.51 227.48 33.3 228.44Q33.49 228.32 33.79 228.02Q34.99 226.8 36.35 223.94'
    'Q38.2 220.02 39.73 214.44Q41.5 207.98 43.57 196.34Z"/></clipPath>'
    '</defs>'
    '<g clip-path="url(#c)">'
    '<rect x="-41" y="-11" width="262" height="262" fill="#D43DD0"/>'
    '<rect x="-41" y="-11" width="262" height="262" fill="url(#g0)"/>'
    '<rect x="-41" y="-11" width="262" height="262" fill="url(#g1)"/>'
    '<rect x="-41" y="-11" width="262" height="262" fill="url(#g2)"/>'
    '<rect x="-41" y="-11" width="262" height="262" fill="url(#g3)"/>'
    '<rect x="-41" y="-11" width="262" height="262" fill="url(#g4)"/>'
    '<rect x="-41" y="-11" width="262" height="262" fill="url(#g5)"/>'
    '<rect x="-41" y="-11" width="262" height="262" fill="url(#g6)"/>'
    '<rect x="-41" y="-11" width="262" height="262" fill="url(#g7)"/>'
    '<rect x="-41" y="-11" width="262" height="262" fill="url(#g8)"/>'
    '</g></svg>'
)

ICON_SVG_BASE64 = base64.b64encode(ICON_SVG.encode("utf-8")).decode("ascii")

CSS_MARKER_START = "/* freehand-acp-logo:start */"
CSS_MARKER_END = "/* freehand-acp-logo:end */"


def t3_theme_logo_css(
    provider_id: str = DEFAULT_PROVIDER_ID,
    accent_color: str = DEFAULT_ACCENT_COLOR,
) -> str:
    """Return CSS that replaces T3's fallback ACP glyph with the Freehand logo."""
    ids = list(dict.fromkeys([provider_id, "freehand", "freehand-acp"]))
    picker_sel = ",".join(f'[data-model-picker-provider="{pid}"] [data-slot="acp-icon-fallback"]' for pid in ids)
    picker_child_sel = ",".join(
        f'[data-model-picker-provider="{pid}"] [data-slot="acp-icon-fallback"]>*' for pid in ids
    )
    accent_sel = f'span[data-provider-accent-color="{accent_color}" i] [data-slot="acp-icon-fallback"]'
    accent_child_sel = f'span[data-provider-accent-color="{accent_color}" i] [data-slot="acp-icon-fallback"]>*'
    accent_label_sel = (
        f'span[data-provider-accent-color="{accent_color}" i]:has([data-slot="acp-icon-fallback"])>span:nth-child(2)'
    )
    return (
        f"{CSS_MARKER_START}"
        f':root{{--freehand-logo:url("data:image/svg+xml;base64,{ICON_SVG_BASE64}")}}'
        f"{picker_sel},{accent_sel}"
        "{background:var(--freehand-logo) center/contain no-repeat!important;"
        "background-color:transparent!important;"
        "color:transparent!important;"
        "border-color:transparent!important;"
        "box-shadow:none!important;"
        "font-size:0!important}"
        f"{picker_child_sel},{accent_child_sel}"
        "{display:none!important}"
        f"{accent_label_sel}"
        "{display:none!important}"
        f"{CSS_MARKER_END}"
    )


def merge_t3_theme_css(
    existing_css: str,
    provider_id: str = DEFAULT_PROVIDER_ID,
    accent_color: str = DEFAULT_ACCENT_COLOR,
) -> str:
    """Idempotently upsert the Freehand logo CSS block into an existing T3 theme CSS string."""
    block = t3_theme_logo_css(provider_id=provider_id, accent_color=accent_color)
    pattern = re.compile(
        re.escape(CSS_MARKER_START) + r".*?" + re.escape(CSS_MARKER_END),
        re.DOTALL,
    )
    if pattern.search(existing_css):
        return pattern.sub(lambda _: block, existing_css, count=1)
    return existing_css + block
