"""Video style presets: name/aliases for matching, description for choosing,
guidance written into the production requirements.

Note (skill boundary): style is a production *goal* — the cloud service does
not guarantee pixel-exact reproduction, and the agent must not promise it.
"""

STYLE_PRESETS = [
    {
        "name": "火柴人",
        "aliases": ["stickman", "stick", "火柴"],
        "description": "极简黑白线条小人，适合幽默叙事、流程演示与抽象概念",
        "guidance": "粗细均匀的黑色线条小人，无复杂背景；肢体动作夸张传神；关键道具用少量高饱和色块强调；转场用擦除/翻页；整体节奏轻快幽默",
    },
    {
        "name": "日漫",
        "aliases": ["anime", "日本动漫", "二次元", "漫画"],
        "description": "日式二维动画：大眼角色、速度线、分镜感强，适合青少年受众与戏剧性叙事",
        "guidance": "日式赛璐璐上色，清晰描线；情绪用速度线、集中线、汗滴等符号表达；对话用气泡字幕；关键情节给特写分镜；色彩鲜明、对比强",
    },
    {
        "name": "儿童绘本卡通",
        "aliases": ["卡通", "绘本", "儿童", "cartoon", "童话"],
        "description": "圆润造型+明亮色彩的绘本风，适合低龄受众与成语/寓言故事",
        "guidance": "造型圆润简洁、比例可爱化；高明度低对比的暖色palette；背景做手绘质感简化；镜头平稳少快切；旁白亲切，字幕大号圆体",
    },
    {
        "name": "水墨国风",
        "aliases": ["水墨", "国风", "中国风", "ink", "古风"],
        "description": "水墨晕染+留白构图，适合传统文化、成语典故、诗词类主题",
        "guidance": "水墨晕染笔触，大量留白；山水元素作背景，人物可略带写意线条；配色以墨色+赭石/花青点缀；转场用墨迹晕开；配乐用古筝/笛等民乐；字幕用楷体/宋体竖排可选",
    },
    {
        "name": "水彩手绘",
        "aliases": ["水彩", "watercolor", "手绘"],
        "description": "透明水彩质感、边缘柔和，适合温情叙事与人文科普",
        "guidance": "湿画法晕染质感，颜料边缘留水痕；纸纹底色；色彩透明层叠；镜头舒缓；适合自然、情感、生活类主题",
    },
    {
        "name": "像素风",
        "aliases": ["pixel", "像素", "8bit", "复古游戏"],
        "description": "8/16-bit 像素美术，适合游戏化叙事、科技史与年轻受众",
        "guidance": "低分辨率像素网格美术，限定调色板（16~32色）；角色动作用逐帧像素动画；UI元素模仿复古游戏（血条、对话框、计分）；配乐用芯片音乐风格",
    },
    {
        "name": "3D卡通",
        "aliases": ["3d", "三维", "皮克斯", "pixar", "3D卡通"],
        "description": "圆润三维渲染、柔和光照，适合产品展示与高预算感叙事",
        "guidance": "圆润低多边形或软胶质感三维模型；柔和三点布光；材质略带次表面散射；镜头可用推拉环绕增强空间感；色彩饱和明快",
    },
    {
        "name": "扁平MG插画",
        "aliases": ["mg", "扁平", "flat", "信息图", "插画"],
        "description": "扁平矢量+运动图形，适合知识科普、数据讲解与概念拆解",
        "guidance": "扁平矢量插画，几何化造型；限定色板（主色+2辅色+中性色）；元素以位移/缩放/旋转入场，节奏卡点；数据用简洁图表动画；无描边或统一细描边",
    },
    {
        "name": "实拍纪录片风",
        "aliases": ["实拍", "纪录片", "写实", "documentary"],
        "description": "真实镜头+采访/空镜质感，适合严肃题材与产品实拍需求",
        "guidance": "写实光影与自然色；空镜+人物采访交替；手持微晃或稳定器滑轨运镜；字幕用无衬线白字黑边；配乐克制、环境音突出",
    },
]


def all_styles() -> list:
    return STYLE_PRESETS


def find_style(name: str):
    """Match a preset by name or alias (case-insensitive, substring-tolerant)."""
    key = (name or "").strip().lower()
    if not key:
        return None
    for preset in STYLE_PRESETS:
        if key == preset["name"].lower() or key in [a.lower() for a in preset["aliases"]]:
            return dict(preset)
    for preset in STYLE_PRESETS:
        candidates = [preset["name"].lower()] + [a.lower() for a in preset["aliases"]]
        if any(key in c or c in key for c in candidates):
            return dict(preset)
    return None


def custom_style(description: str) -> dict:
    return {"name": "自定义风格", "aliases": [], "description": description,
            "guidance": description}


def style_names() -> list:
    return [p["name"] for p in STYLE_PRESETS]
