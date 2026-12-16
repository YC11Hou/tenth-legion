"""Every AI Tenth Legion can use and what each way of running it can do. Adding a compatible provider = one row here.

runtime "claude-code" the Claude Code program (also drives a provider with an Anthropic-compatible address)
 "codex" the Codex CLI
 "builtin" Tenth Legion's own tool loop over an OpenAI-compatible address (no program to install)
 "compatible" claude-code when it is installed and the provider has such an address, else builtin
group "plan" a subscription already paid for, "key" billed by use, "local", "custom"; the list keeps that order
Addresses and model names come from each provider's own documentation, checked 2026-12-16; users can override both, except
a plan's address: its terms tie it to that address and to the Claude Code program, never to Tenth Legion's own loop.
"""
from __future__ import annotations

SMALL_ALIASES = ("haiku",)          # what callers ask for when a small fast model is enough
CAPABILITIES = {
    "tools": "commands, reading and editing files", "gates": "Tenth Legion's safety checks before every action",
    "resume": "continue an earlier conversation", "stream": "words appear while they are written",
    "steer": "a message sent mid-task is read at the next step", "mcp": "connectors (mail, browser, ...)",
    "subagents": "parallel helpers", "terminal": "the live terminal view of a project agent",
    "background": "long commands in the background", "images": "reading pictures", "search": "web search",
    "usage": "plan usage, which idle-time work needs",
}
_FULL = frozenset(CAPABILITIES)
RUNTIMES = {
    "claude-code": _FULL,
    "codex": frozenset({"tools", "gates", "resume", "stream", "steer", "mcp", "images", "search"}),
    "builtin": frozenset({"tools", "gates", "resume", "stream", "steer"}),
}


def _key(name, openai_url, model, small="", anthropic_url="", env="", page="", images=False, **more):
    return {**dict(name=name, runtime="compatible", kind="key", group="key", openai_url=openai_url, anthropic_url=anthropic_url, model=model,
                   small_model=small, key_env=env, key_url=page, images=images), **more}


def _plan(name, url, model, small, page, **settings):
    """A coding plan: the plan's own key and address, driving Claude Code. SETTINGS: what its guide adds to the environment."""
    return dict(name=name, runtime="claude-code", kind="key", group="plan", openai_url="", anthropic_url=url, model=model,
                small_model=small, key_url=page, settings=settings)


_GLM = {"API_TIMEOUT_MS": "3000000", "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "512000"}
PROVIDERS = {
    "claude": dict(name="Claude Code", runtime="claude-code", kind="cli", group="plan", login="claude auth login", images=True,
                   install="https://code.claude.com/docs/en/setup"),
    "codex": dict(name="Codex (ChatGPT)", runtime="codex", kind="cli", group="plan", login="codex login", images=True, accepts_key=True,
                  install="https://learn.chatgpt.com/docs/codex/cli", key_url="https://platform.openai.com/api-keys"),
    "glm-plan": _plan("GLM Coding Plan (bigmodel.cn)", "https://open.bigmodel.cn/api/anthropic", "glm-5.4[1m]", "glm-5.3-flash[1m]",
                      "https://bigmodel.cn/apikey/coding-plan-per", **_GLM),
    "zai-plan": _plan("GLM Coding Plan (Z.ai)", "https://api.z.ai/api/anthropic", "glm-5.4[1m]", "glm-5.3-flash[1m]",
                      "https://z.ai/manage-apikey/apikey-list", **_GLM),
    "minimax-plan-cn": _plan("MiniMax M Plan (minimax.cn)", "https://api.minimax.cn/anthropic", "MiniMax-M4[1m]", "MiniMax-M4[1m]",
                             "https://platform.minimax.cn/console/plan"),
    "minimax-plan": _plan("MiniMax M Plan (minimax.io)", "https://api.minimax.io/anthropic", "MiniMax-M4[1m]", "MiniMax-M4[1m]",
                          "https://platform.minimax.io/console/plan"),
    "ark-plan": _plan("Volcengine Coding Plan", "https://ark.cn-beijing.volces.com/api/coding", "ark-code-latest",
                      "doubao-seed-2.1-lite", "https://console.volcengine.com/ark"),
    "step-plan": _plan("StepFun Step Plan", "https://api.stepfun.com/step_plan", "step-5", "step-3.7-flash",
                       "https://platform.stepfun.com/interface-key"),
    "anthropic": _key("Anthropic API", "https://api.anthropic.com/v1", "claude-opus-5-5", "claude-haiku-5-5",
                      "https://api.anthropic.com", "ANTHROPIC_API_KEY", "https://platform.claude.com/settings/keys", True, auth="api_key"),
    "openai": _key("OpenAI API", "https://api.openai.com/v1", "gpt-6.2-sol", "gpt-6-luna", env="OPENAI_API_KEY",
                   page="https://platform.openai.com/api-keys", images=True, api="responses"),
    "gemini": _key("Google Gemini API", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-4-carbon", "gemini-4-hydrogen",
                   env="GEMINI_API_KEY", page="https://aistudio.google.com/apikey", images=True),
    "deepseek": _key("DeepSeek", "https://api.deepseek.com", "deepseek-v4-pro", "deepseek-flash", "https://api.deepseek.com/anthropic",
                     "DEEPSEEK_API_KEY", "https://platform.deepseek.com/api_keys"),
    "kimi": _key("Kimi (Moonshot)", "https://api.moonshot.ai/v1", "kimi-k3.1-pro", "kimi-k3", "https://api.moonshot.ai/anthropic",
                 "MOONSHOT_API_KEY", "https://platform.kimi.ai"),
    "glm": _key("GLM (Z.ai)", "https://api.z.ai/api/paas/v4", "glm-5.4", "glm-5.3-flash", "https://api.z.ai/api/anthropic",
                page="https://docs.z.ai"),
    "kimi-cn": _key("Kimi (moonshot.cn)", "https://api.moonshot.cn/v1", "kimi-k3.1-pro", "kimi-k3", "https://api.moonshot.cn/anthropic",
                    page="https://platform.kimi.com/console/api-keys"),
    "glm-cn": _key("GLM (bigmodel.cn)", "https://open.bigmodel.cn/api/paas/v4", "glm-5.4", "glm-5.3-flash",
                   "https://open.bigmodel.cn/api/anthropic", page="https://bigmodel.cn/usercenter/proj-mgmt/apikeys"),
    "qwen": _key("Qwen (Alibaba Model Studio)", "", "qwen4-max", "qwen3.8-flash", env="DASHSCOPE_API_KEY", needs_url=True,
                 page="https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope",
                 url_hint="https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"),
    "minimax": _key("MiniMax", "https://api.minimax.io/v1", "MiniMax-M4", "MiniMax-M3.1-Flash", "https://api.minimax.io/anthropic",
                    page="https://platform.minimax.io"),
    "minimax-cn": _key("MiniMax (minimax.cn)", "https://api.minimax.cn/v1", "MiniMax-M4", "MiniMax-M3.1-Flash",
                       "https://api.minimax.cn/anthropic", page="https://platform.minimax.cn"),
    "doubao": _key("Doubao (Volcengine Ark)", "https://ark.cn-beijing.volces.com/api/v3", "doubao-seed-2-1-pro-260915",
                   "doubao-seed-2-1-lite-260915", env="ARK_API_KEY", page="https://console.volcengine.com/ark"),
    "mimo": _key("Xiaomi MiMo", "https://api.xiaomimimo.com/v1", "mimo-v2.6-pro", "mimo-v2.6-flash", "https://api.xiaomimimo.com/anthropic",
                 "MIMO_API_KEY", "https://mimo.mi.com"),
    "xai": _key("xAI Grok", "https://api.x.ai/v1", "grok-4.7", env="XAI_API_KEY", page="https://console.x.ai"),
    "mistral": _key("Mistral", "https://api.mistral.ai/v1", "mistral-large-latest", "mistral-small-latest", env="MISTRAL_API_KEY",
                    page="https://console.mistral.ai"),
    "groq": _key("Groq", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b", "openai/gpt-oss-20b", env="GROQ_API_KEY",
                 page="https://console.groq.com/keys"),
    "openrouter": _key("OpenRouter", "https://openrouter.ai/api/v1", "", anthropic_url="https://openrouter.ai/api",
                       env="OPENROUTER_API_KEY", page="https://openrouter.ai/keys", needs_model=True),
    "ollama": _key("Ollama (on this Mac)", "http://localhost:11434/v1", "", anthropic_url="http://localhost:11434", needs_model=True,
                   page="https://docs.ollama.com", local=True, group="local"),
    "lmstudio": _key("LM Studio (on this Mac)", "http://localhost:1234/v1", "", anthropic_url="http://localhost:1234", needs_model=True,
                     env="LM_API_TOKEN", page="https://lmstudio.ai/docs", local=True, group="local"),
    "custom": _key("Another OpenAI-compatible address", "", "", needs_url=True, needs_model=True, local=True, group="custom"),
}
# Plans whose written terms forbid scripts or non-interactive use, which an assistant's background work is. Listed, never offered.
CLOSED = {
    "kimi-plan": ("Kimi Code", "https://www.kimi.com/code/docs/en/kimi-code/community-guidelines.html"),
    "qwen-plan": ("Qwen Coding / Token Plan", "https://help.aliyun.com/zh/model-studio/token-plan-faq"),
    "mimo-plan": ("Xiaomi MiMo Token Plan", "https://mimo.mi.com/static/docs/tokenplan/Token%20Plan/subscription.md"),
    "tencent-plan": ("Tencent Cloud Coding / Token Plan", "https://cloud.tencent.com/document/product/1823/130060"),
    "qianfan-plan": ("Baidu Qianfan Token Plan", "https://cloud.baidu.com/doc/qianfan/s/mmt8h5mfp"),
}


def capabilities(provider: str, runtime: str) -> frozenset:
    """What PROVIDER can do run this way: the runtime's abilities less what only its own maker's service has."""
    caps, spec = set(RUNTIMES.get(runtime, frozenset())), PROVIDERS.get(provider) or {}
    if runtime == "claude-code" and provider != "claude":
        caps.discard("usage")
        if provider != "anthropic":
            caps.discard("search")
    if runtime == "builtin" and spec.get("images"):
        caps.add("images")
    if runtime == "claude-code" and not spec.get("images"):
        caps.discard("images")
    return frozenset(caps)


def lost(caps) -> list:
    """What is missing compared with Claude Code, in table order."""
    return [c for c in CAPABILITIES if c not in caps]
