from __future__ import annotations

import inspect
import json
import math
import re
import ast
import shlex
import subprocess
import unicodedata
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from typing import Callable

import httpx

from app import knowledge, vision
from app.config import build_solver_env
from app.db import normalize_text


_SYSTEM_PROMPT = knowledge.DEFAULT_SYSTEM_PROMPT
_LLM_MAX_ATTEMPTS = 3
_LLM_RETRY_BACKOFF = (1.5, 3.0)
_LLM_PER_ATTEMPT_TIMEOUT_CAP = 45.0
_RETRYABLE_HTTP_STATUS = {408, 429, 500, 502, 503, 504}
_CHOICE_TYPES = {"single", "multiple", "judge"}
_JUDGMENTS = {
    "对": "对", "正确": "对", "是": "对", "true": "对", "√": "对",
    "错": "错", "错误": "错", "否": "错", "false": "错", "×": "错",
}


class SolverTransientError(RuntimeError):
    pass


class SolverResponseError(RuntimeError):
    """模型返回内容无法解析为合法答案（区别于网络/限流类瞬态错误）。"""


_ANSWER_KEYS = (
    "answers", "answer", "selected_answers", "selectedAnswers",
    "selected_options", "selectedOptions", "answer_list", "answerList",
    "selected",
)
_PARSE_MAX_ATTEMPTS = 3
_DEFAULT_MAX_TOKENS = 8192


def _preview(text: object, limit: int = 240) -> str:
    if text is None:
        return "<空响应>"
    snippet = re.sub(r"\s+", " ", str(text)).strip()
    if not snippet:
        return "<空响应>"
    return snippet[:limit] + ("…" if len(snippet) > limit else "")


def _error_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except (json.JSONDecodeError, ValueError):
        return _preview(getattr(response, "text", ""), 300)
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("code") or err)[:300]
        if err:
            return str(err)[:300]
        return str(body.get("message") or body.get("msg") or body)[:300]
    return _preview(body, 300)


def _api_error_message(error: object) -> tuple[str, str]:
    if isinstance(error, dict):
        message = error.get("message") or error.get("msg") or error.get("code") or error
        code = error.get("code") or error.get("type") or ""
        return str(message)[:300], str(code)
    return str(error)[:300], ""


def _is_rate_like(message: str, code: str) -> bool:
    combined = f"{message} {code}".lower()
    return any(key in combined for key in (
        "rate limit", "too many requests", "overloaded", "capacity",
        "busy", "temporarily", "timeout", "限流", "繁忙", "稍后", "超时", "拥挤",
    ))


def _proxy_url(network_cfg: dict) -> str:
    proxy = (network_cfg.get("proxy_url") or "").strip()
    if not proxy:
        raise ValueError("自定义代理模式必须填写代理地址（proxy_url）")
    return proxy


def build_httpx_client(network_cfg: dict, timeout_sec: float) -> httpx.Client:
    mode = network_cfg.get("mode", "system")
    if mode == "direct":
        return httpx.Client(timeout=timeout_sec, trust_env=False, proxy=None)
    if mode == "system":
        return httpx.Client(timeout=timeout_sec, trust_env=True)
    if mode == "custom":
        return httpx.Client(timeout=timeout_sec, trust_env=False, proxy=_proxy_url(network_cfg))
    raise ValueError(f"不支持的解题代理模式：{mode}")


def _key(text: str) -> str:
    return normalize_text(unicodedata.normalize("NFKC", text))


def _answer_like(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return len(value) > 0
    return isinstance(value, (bool, int, float))


def _is_bool_option_map(value: dict) -> bool:
    if not value:
        return False
    truthy = {"true", "1", "对", "正确", "是", "√", "yes"}
    falsy = {"false", "0", "错", "错误", "否", "×", "no"}
    flags = 0
    for item in value.values():
        if isinstance(item, bool):
            flags += 1
        elif isinstance(item, str) and item.strip().lower() in truthy | falsy:
            flags += 1
    return flags == len(value)


def _answer_node(obj: object, depth: int = 0) -> dict | None:
    """在任意 JSON 包裹结构中找到携带 answers 的对象，并统一成 answers 键。"""
    if depth > 7:
        return None
    if isinstance(obj, dict):
        for key in _ANSWER_KEYS:
            if key in obj and _answer_like(obj[key]):
                value = obj[key]
                nested = _answer_node(value, depth + 1)
                if nested is not None:
                    return nested
                if not isinstance(value, dict) or _is_bool_option_map(value):
                    return {**obj, "answers": value}
        for value in obj.values():
            node = _answer_node(value, depth + 1)
            if node is not None:
                return node
    elif isinstance(obj, list):
        if obj and all(not isinstance(item, (dict, list)) for item in obj):
            return {"answers": obj}
        for item in obj:
            node = _answer_node(item, depth + 1)
            if node is not None:
                return node
    return None


def _iter_json_spans(text: str):
    """从每个括号起点做感知字符串的配对扫描，产出可能的 JSON 片段。"""
    n = len(text)
    for start, char in enumerate(text):
        if char not in "{[":
            continue
        depth = 0
        in_string = False
        escaped = False
        for end in range(start, n):
            current = text[end]
            if in_string:
                if escaped:
                    escaped = False
                elif current == "\\":
                    escaped = True
                elif current == '"':
                    in_string = False
                continue
            if current == '"':
                in_string = True
            elif current in "{[":
                depth += 1
            elif current in "}]":
                depth -= 1
                if depth == 0:
                    yield text[start:end + 1]
                    break


def _relax_json(candidate: str) -> str:
    relaxed = re.sub(r",\s*([}\]])", r"\1", candidate)
    return relaxed.replace("“", '"').replace("”", '"')


def _parse_json(raw: object) -> dict:
    if isinstance(raw, dict):
        node = _answer_node(raw)
        if node is not None:
            return node
        raise SolverResponseError(f"解题 JSON 中没有 answers 字段：{_preview(raw)}")
    if not isinstance(raw, str) or not raw.strip():
        raise SolverResponseError("解题响应为空（模型未返回任何文本）")

    text = raw.strip()
    candidates = [text]
    fence = re.search(r"```(?:json|JSON)?\s*(.*?)```", text, re.S)
    if fence and fence.group(1).strip():
        candidates.insert(0, fence.group(1).strip())
    candidates.extend(_iter_json_spans(text))

    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        variants = [candidate, _relax_json(candidate)]
        try:
            variants.append(ast.literal_eval(candidate))
        except (ValueError, SyntaxError):
            pass
        for variant in variants:
            if isinstance(variant, str):
                try:
                    obj = json.loads(variant)
                except (json.JSONDecodeError, ValueError):
                    continue
            else:
                obj = variant
            node = _answer_node(obj)
            if node is not None:
                return node
    raise SolverResponseError(
        f"解题响应未包含可识别的 answers JSON；响应片段：{_preview(text)}"
    )


def _option_labels(question: dict) -> set[str]:
    labels = set()
    for option in question.get("options") or []:
        if isinstance(option, dict):
            label = str(option.get("label") or "").strip()
            if label:
                labels.add(label)
    return labels


def _split_choice_tokens(text: str, labels: set[str]) -> list[str] | None:
    """把 'ABC'、'A,C、D'、'A C' 这类短答案串拆成选项标签。"""
    compact = text.strip()
    if not compact or len(compact) > 40:
        return None
    upper_labels = {label.upper() for label in labels}
    if re.fullmatch(r"[A-Za-z]{2,8}", compact):
        chars = [ch.upper() for ch in compact]
        if not upper_labels or any(ch in upper_labels for ch in chars):
            return chars
    tokens = [tok for tok in re.split(r"[\s,，、;；/|]+", compact) if tok]
    if len(tokens) < 2:
        return None
    valid = 0
    for tok in tokens:
        upper = tok.upper()
        if tok in labels or upper in upper_labels or tok in _JUDGMENTS:
            valid += 1
        elif re.fullmatch(r"[A-Za-z]", tok):
            valid += 1
    if valid == len(tokens):
        return tokens
    return None


def _coerce_answers(raw: object, question: dict) -> list:
    """把模型各种常见返回形态归一化成答案数组，无法识别时抛 SolverResponseError。"""
    qtype = question.get("q_type")
    blank_count = int(question.get("blank_count") or 0)
    labels = _option_labels(question)

    if isinstance(raw, (list, tuple)):
        items = []
        for item in raw:
            if isinstance(item, dict):
                value = (
                    item.get("label") or item.get("answer") or item.get("value")
                    or item.get("text") or item.get("content")
                )
                if value is None:
                    raise SolverResponseError(f"答案选项结构无法识别：{_preview(item, 120)}")
                items.append(value)
            else:
                items.append(item)
        return items

    if isinstance(raw, dict):
        if qtype in _CHOICE_TYPES and _is_bool_option_map(raw):
            picked = []
            for key, value in raw.items():
                truthy = value is True or (
                    isinstance(value, str) and value.strip().lower()
                    in {"true", "1", "对", "正确", "是", "√", "yes"}
                )
                if truthy:
                    picked.append(str(key))
            return picked

        def sort_key(key: str):
            match = re.search(r"\d+", str(key))
            return (0, int(match.group())) if match else (1, str(key))

        values = []
        for key in sorted(raw.keys(), key=sort_key):
            value = raw[key]
            if isinstance(value, (list, tuple)):
                values.extend(value)
            elif isinstance(value, dict):
                nested = value.get("answer") or value.get("text") or value.get("value")
                if nested is None:
                    raise SolverResponseError(f"答案对象结构无法识别：{_preview(value, 120)}")
                values.append(nested)
            elif value is not None:
                values.append(value)
        return values

    if isinstance(raw, bool):
        return ["对" if raw else "错"]
    if isinstance(raw, (int, float)):
        return [raw]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise SolverResponseError("answers 为空字符串")
        if text[0] in "[{":
            try:
                return _coerce_answers(json.loads(text), question)
            except (json.JSONDecodeError, ValueError):
                pass
        if qtype == "fill_blank" and blank_count > 1:
            parts = [
                p.strip()
                for p in re.split(r"\s*(?:\|\||###|[\n\r]+|；{1,2}|;{1,2})\s*", text)
                if p.strip()
            ]
            if len(parts) == blank_count:
                return parts
        if qtype in _CHOICE_TYPES:
            split_labels = _split_choice_tokens(text, labels)
            if split_labels is not None:
                return split_labels
        return [text]

    raise SolverResponseError(f"answers 字段类型无法识别：{type(raw).__name__}")


def _command(value: str, field: str) -> list[str]:
    value = (value or "").strip()
    if not value:
        raise ValueError(f"请填写 Agent 命令（{field}）")
    if Path(value).is_file():
        return [value]
    try:
        return shlex.split(value)
    except ValueError as exc:
        raise ValueError(f"Agent 命令格式不正确（{field}）") from exc


_TEXT_ANSWER_PATTERN = re.compile(
    r"(?:正确答案|参考答案|正确选项|答案[是为：:]?|应选|故选|本题选|选择|选)"
    r"[\s是为：:*_`（(]*"
    r"([A-Za-z][A-Za-z、,，/\s]{0,30}?|正确|错误|√|×|对|错)"
    r"(?=[\s*_`）)。.;；,，\n]|$)"
)
_TEXT_STRIP_CHARS = " *#`\t。.;；，,、）)】]\"'“”"


def _extract_text_answer_node(raw: object, question: dict) -> dict | None:
    """模型不按 JSON 返回时，从“正确选项：ABC”这类结论句中兜底提取答案。

    只处理选择/判断题，并且提取结果必须能匹配当前选项，避免把解析正文里的
    “A 正确、B 错误”误当成最终答案。
    """
    if not isinstance(raw, str) or question.get("q_type") not in _CHOICE_TYPES:
        return None
    candidates: list[str] = []
    for match in _TEXT_ANSWER_PATTERN.finditer(raw):
        captured = match.group(1).strip(_TEXT_STRIP_CHARS)
        if captured:
            candidates.append(captured)
    lines = [line.strip(_TEXT_STRIP_CHARS) for line in raw.splitlines() if line.strip()]
    if lines:
        candidates.append(lines[0])

    for text in reversed(candidates):
        try:
            coerced = _coerce_answers(text, question)
            labels, _texts = _answers(question, coerced)
        except SolverResponseError:
            continue
        if labels:
            return {"answers": labels, "reasoning": raw.strip()[:2000], "extracted_from_text": True}
    return None


def _answers(question: dict, raw: object) -> tuple[list[str], list[str]]:
    raw = _coerce_answers(raw, question)
    if not isinstance(raw, list) or not raw:
        raise SolverResponseError("解题返回的答案为空或格式不正确")
    answers: list[str] = []
    for item in raw:
        if isinstance(item, bool):
            answers.append("对" if item else "错")
        elif isinstance(item, (int, float)):
            answers.append(str(item))
        elif isinstance(item, str) and item.strip():
            answers.append(item.strip())
        else:
            raise SolverResponseError("解题返回的答案为空或格式不正确")
    q_type = question["q_type"]
    if q_type == "fill_blank":
        if len(answers) != question["blank_count"]:
            raise SolverResponseError(
                f"解题返回的答案数量({len(answers)})与空位数({question['blank_count']})不一致"
            )
        return answers, answers.copy()
    if q_type not in _CHOICE_TYPES:
        raise SolverResponseError(f"无法处理题型：{q_type}")
    if q_type != "multiple" and len(answers) != 1:
        raise SolverResponseError("单选题或判断题必须返回一个答案")

    options = question.get("options", [])
    labels = {_key(opt["label"]): opt for opt in options}
    texts = {_key(opt["text"]): opt for opt in options}
    resolved: dict[str, str] = {}
    for answer in answers:
        key = _key(answer)
        option = labels.get(key) or labels.get(key.rstrip(".、:．）)")) or texts.get(key)
        if q_type == "judge" and option is None and key in _JUDGMENTS:
            judgment = _JUDGMENTS[key]
            option = next(
                (opt for opt in options if _JUDGMENTS.get(_key(opt["text"])) == judgment),
                None,
            )
            if not options:
                resolved[judgment] = judgment
                continue
        if option is None:
            valid_labels = "、".join(str(opt.get("label")) for opt in options) or "无选项"
            raise SolverResponseError(
                f"解题返回的答案“{_preview(answer, 40)}”无法匹配当前题目的选项（{valid_labels}）"
            )
        resolved[option["label"]] = option["text"]
    return list(resolved), list(resolved.values())


class QuestionSolver:
    def __init__(self, db, bus) -> None:
        self.db = db
        self.bus = bus

    def solve(
        self, question: dict, cfg: dict, use_bank: bool = True, *,
        capture_images: Callable[[], list[dict]] | None = None,
    ) -> dict:
        allow_unverified = cfg.get("quiz", {}).get("use_unverified_bank", False)
        question_fields = {
            "q_type": question["q_type"],
            "stem": question["stem"],
            "options": question.get("options", []),
        }
        if use_bank:
            row = self.db.find_question(**question_fields, verified_only=not allow_unverified)
            if row is not None:
                answers = row["answers"]
                if question["q_type"] in _CHOICE_TYPES and row.get("answer_texts"):
                    current = {_key(opt["text"]): opt["label"] for opt in question_fields["options"]}
                    mapped = [current.get(_key(item)) for item in row["answer_texts"]]
                    if all(mapped):
                        answers = mapped
                return self._result(
                    question,
                    {
                        "answers": answers,
                        "reasoning": row.get("explanation", ""),
                        "confidence": float(row.get("verified", False)),
                    },
                    "bank",
                )

        solver_cfg = cfg.get("solver", {})
        result = None
        llm_question = question
        if capture_images is not None:
            try:
                if solver_cfg.get("vision", {}).get("enabled") is True:
                    enhanced = vision.enhance_or_solve(question, capture_images(), cfg, self.bus)
                    if enhanced.get("status") == "direct":
                        result = self._result(question, enhanced, "vision_api")
                    elif enhanced.get("status") == "transcribed":
                        llm_question = self._with_transcription(question, enhanced)
                else:
                    vision.warn_fallback(self.bus, "视觉辅助未启用")
            except Exception:
                vision.warn_fallback(self.bus, "视觉截图或答案无法使用")
        system_prompt, context = _SYSTEM_PROMPT, ""
        if result is None:
            try:
                prepared = knowledge.build_solver_context(self.db, question, cfg, self.bus)
                prepared_prompt, prepared_context = prepared["system_prompt"], prepared["context"]
                if not isinstance(prepared_prompt, str) or not isinstance(prepared_context, str):
                    raise TypeError("Invalid knowledge context")
                system_prompt, context = prepared_prompt, prepared_context
            except Exception as exc:
                knowledge.warn_fallback(self.bus, exc)
        if result is None and llm_question is not question:
            try:
                result = self._solve_text(
                    llm_question, solver_cfg, original_question=question, system_prompt=system_prompt, context=context,
                )
            except Exception:
                vision.warn_fallback(self.bus, "转写文本解题未成功")
        if result is None:
            result = self._solve_text(question, solver_cfg, system_prompt=system_prompt, context=context)

        if use_bank and allow_unverified:
            self.db.upsert_question(
                **question_fields,
                answers=result["answers"],
                answer_texts=result["answer_texts"],
                explanation=result["reasoning"],
                source=result["source"],
                verified=False,
                node_name=question.get("node_name", ""),
                course_key=question.get("course_key", ""),
            )
        return result

    @staticmethod
    def _with_transcription(question: dict, enhanced: dict) -> dict:
        llm_question = dict(question)
        if stem := enhanced["stem_latex"]:
            llm_question["stem"] = f"{question['stem']}\n[图片转写] {stem}"
        option_texts = enhanced["option_texts"]
        llm_question["options"] = [
            {**option, "text": f"{option['text']}\n[图片转写] {option_texts[option['label']]}"}
            if option["label"] in option_texts else dict(option)
            for option in question.get("options", [])
        ]
        return llm_question

    def _solve_text(
        self, question: dict, solver_cfg: dict, *, original_question: dict | None = None,
        system_prompt: str = _SYSTEM_PROMPT, context: str = "",
    ) -> dict:
        network_cfg = solver_cfg.get("network", {})
        timeout = float(solver_cfg.get("timeout_sec", 60))
        payload_question = {**question, "knowledge_context": context} if context else question
        base_question_json = json.dumps(payload_question, ensure_ascii=False)
        channel = solver_cfg.get("channel", "llm_api")
        source = channel if channel == "llm_api" else f"agent:{solver_cfg.get('agent', {}).get('preset', 'codex_cli')}"
        correction = ""
        last_format_error: Exception | None = None

        for attempt in range(1, _PARSE_MAX_ATTEMPTS + 1):
            question_json = base_question_json + correction
            prompt = f"{system_prompt}\n\n题目：\n{question_json}"
            try:
                if channel == "llm_api":
                    raw = self._call_with_prompt(
                        self._llm_api_with_retry, solver_cfg.get("llm_api", {}), network_cfg, timeout,
                        question_json, system_prompt=system_prompt,
                    )
                elif channel == "agent":
                    agent_cfg = solver_cfg.get("agent", {})
                    preset = agent_cfg.get("preset", "codex_cli")
                    source = f"agent:{preset}"
                    raw = self._agent(agent_cfg, preset, network_cfg, timeout, payload_question, prompt)
                else:
                    raise ValueError(f"不支持的解题通道：{channel}")

                try:
                    try:
                        payload = _parse_json(raw)
                    except SolverResponseError as parse_exc:
                        extracted = _extract_text_answer_node(raw, question)
                        if extracted is None:
                            raise parse_exc
                        self.bus.log(
                            "INFO", "solver",
                            "模型未按 JSON 返回，已从自然语言结论中提取答案",
                        )
                        payload = extracted

                    if original_question is None:
                        return self._result(question, payload, source)
                    try:
                        return self._result(original_question, payload, source)
                    except SolverResponseError:
                        answers, _ = _answers(question, payload.get("answers"))
                        return self._result(original_question, {**payload, "answers": answers}, source)
                except SolverResponseError as exc:
                    last_format_error = exc
                    if attempt >= _PARSE_MAX_ATTEMPTS:
                        raise
                    delay = 1.0 * attempt
                    self.bus.log(
                        "WARN", "solver",
                        f"第 {attempt}/{_PARSE_MAX_ATTEMPTS} 次答案未通过校验（{exc}），"
                        f"{delay:g} 秒后要求模型按格式修正",
                    )
                    correction = self._format_correction(exc, attempt)
                    sleep(delay)
                    continue

            except SolverTransientError:
                raise
            except httpx.HTTPStatusError as exc:
                raise RuntimeError(
                    f"解题请求失败，HTTP {exc.response.status_code}：{_error_detail(exc.response)}"
                ) from exc
            except (httpx.TimeoutException, subprocess.TimeoutExpired) as exc:
                raise SolverTransientError(f"解题超时（{timeout:g} 秒）") from exc
            except httpx.RequestError as exc:
                raise SolverTransientError(f"无法连接或启动解题服务（{type(exc).__name__}）") from exc
            except OSError as exc:
                raise RuntimeError(f"无法连接或启动解题服务（{type(exc).__name__}）") from exc
            except ValueError:
                # 配置缺失、通道不支持等：重试无意义，直接抛出
                raise
            except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
                last_format_error = exc
                if attempt >= _PARSE_MAX_ATTEMPTS:
                    raise RuntimeError(f"解题服务返回的响应格式不正确：{type(exc).__name__}") from exc
                delay = 1.0 * attempt
                self.bus.log(
                    "WARN", "solver",
                    f"第 {attempt}/{_PARSE_MAX_ATTEMPTS} 次响应结构异常（{type(exc).__name__}），"
                    f"{delay:g} 秒后重试",
                )
                correction = self._format_correction(exc, attempt)
                sleep(delay)

        raise SolverResponseError(f"解题响应多次修正后仍无法使用：{last_format_error}")

    @staticmethod
    def _format_correction(exc: Exception, attempt: int) -> str:
        return (
            "\n\n【输出格式纠正】上一次回答无法被程序解析"
            f"（第 {attempt} 次尝试，原因：{_preview(str(exc), 180)}）。"
            "本次必须严格只输出一个 JSON 对象，不要 Markdown 代码块、不要解释性前后缀，"
            '格式为 {"reasoning": "简要理由", "answers": ["答案"]}。'
            "answers 必须是数组：单选/判断只放一个选项字母，多选放全部选项字母，"
            "填空题按空位顺序逐项填写。"
        )

    @staticmethod
    def _result(question: dict, payload: dict, source: str) -> dict:
        answers, texts = _answers(question, payload.get("answers"))
        confidence = payload.get("confidence", 0.0)
        if not isinstance(confidence, (int, float)) or not math.isfinite(confidence):
            confidence = 0.0
        return {
            "answers": answers,
            "answer_texts": texts,
            "confidence": float(min(1.0, max(0.0, confidence))),
            "reasoning": str(payload.get("reasoning") or ""),
            "source": source,
        }

    @staticmethod
    def _call_with_prompt(method, *args, system_prompt: str | None):
        if system_prompt and system_prompt != _SYSTEM_PROMPT:
            try:
                parameter = inspect.signature(method, follow_wrapped=False).parameters.get("system_prompt")
            except (TypeError, ValueError):
                parameter = None
            if parameter is not None and parameter.kind in {
                inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD,
            }:
                return method(*args, system_prompt=system_prompt)
        return method(*args)

    def _llm_api_with_retry(
        self, cfg: dict, network: dict, timeout: float, question_json: str, *, system_prompt: str | None = None,
    ) -> str:
        attempt_timeout = min(timeout, _LLM_PER_ATTEMPT_TIMEOUT_CAP)
        for attempt in range(1, _LLM_MAX_ATTEMPTS + 1):
            try:
                return self._call_with_prompt(
                    self._llm_api, cfg, network, attempt_timeout, question_json, system_prompt=system_prompt,
                )
            except SolverTransientError as exc:
                reason = str(exc)
                if attempt == _LLM_MAX_ATTEMPTS:
                    raise
            except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                if isinstance(exc, httpx.HTTPStatusError):
                    status = exc.response.status_code
                    if status not in _RETRYABLE_HTTP_STATUS:
                        raise RuntimeError(
                            f"解题请求失败，HTTP {status}：{_error_detail(exc.response)}"
                        ) from exc
                    reason = f"解题请求失败，HTTP 状态码 {status}"
                elif isinstance(exc, httpx.TimeoutException):
                    reason = f"解题超时（{attempt_timeout:g} 秒）"
                else:
                    reason = f"无法连接或启动解题服务（{type(exc).__name__}）"

                if attempt == _LLM_MAX_ATTEMPTS:
                    raise SolverTransientError(reason) from exc
            delay = _LLM_RETRY_BACKOFF[min(attempt - 1, len(_LLM_RETRY_BACKOFF) - 1)]
            self.bus.log(
                "WARN", "solver",
                f"解题请求暂未成功（{reason}），{delay:g} 秒后第 {attempt + 1}/{_LLM_MAX_ATTEMPTS} 次重试",
            )
            sleep(delay)

    @staticmethod
    def _llm_api(
        cfg: dict, network: dict, timeout: float, question_json: str, *, system_prompt: str | None = None,
    ) -> str:
        fields = {key: (cfg.get(key) or "").strip() for key in ("base_url", "api_key", "model")}
        missing = [key for key, val in fields.items() if not val]
        if missing:
            raise ValueError(f"请填写 LLM API 配置：{', '.join(missing)}")
        url = f"{fields['base_url'].rstrip('/')}/chat/completions"
        headers = {"Authorization": f"Bearer {fields['api_key']}"}
        try:
            max_tokens = int(cfg.get("max_tokens") or _DEFAULT_MAX_TOKENS)
        except (TypeError, ValueError):
            max_tokens = _DEFAULT_MAX_TOKENS

        with build_httpx_client(network, timeout) as client:
            payload = {
                "model": fields["model"],
                "messages": [
                    {"role": "system", "content": system_prompt or _SYSTEM_PROMPT},
                    {"role": "user", "content": question_json},
                ],
                "max_tokens": max_tokens,
                "response_format": {"type": "json_object"},
            }
            model_lower = fields["model"].lower()
            if not any(tag in model_lower for tag in ("reasoner", "-r1", "v4", "flash", "o1", "o3")):
                payload["temperature"] = cfg.get("temperature", 0.1)
            effort = (cfg.get("reasoning_effort") or "").strip().lower()
            if effort in {"none", "minimal", "low", "medium", "high"}:
                payload["reasoning_effort"] = effort

            length_boosted = False
            for _internal in range(4):
                response = client.post(url, headers=headers, json=payload)
                status = response.status_code

                if status == 400:
                    body_lower = response.text.lower()
                    if "reasoning_effort" in payload and "reasoning" in body_lower:
                        payload.pop("reasoning_effort", None)
                        continue
                    if "max_tokens" in payload and (
                        "max_tokens" in body_lower or "max completion tokens" in body_lower
                    ):
                        payload.pop("max_tokens", None)
                        continue
                    if "response_format" in payload and (
                        "response_format" in body_lower or "json_object" in body_lower
                    ):
                        payload.pop("response_format", None)
                        continue
                    raise RuntimeError(f"解题 API 拒绝请求（HTTP 400）：{_error_detail(response)}")
                if status in (401, 403):
                    raise RuntimeError(
                        f"解题 API 鉴权失败（HTTP {status}），请检查 API Key、模型权限：{_error_detail(response)}"
                    )
                if status == 402:
                    raise RuntimeError(f"解题 API 账户余额或额度不足（HTTP 402）：{_error_detail(response)}")
                if status >= 400:
                    if status in _RETRYABLE_HTTP_STATUS:
                        response.raise_for_status()
                    raise RuntimeError(f"解题 API 请求失败（HTTP {status}）：{_error_detail(response)}")

                try:
                    data = response.json()
                except (json.JSONDecodeError, ValueError):
                    raise SolverTransientError(
                        f"解题服务返回了非 JSON 响应：{_preview(response.text, 300)}"
                    )

                if isinstance(data, dict) and data.get("error"):
                    message, code = _api_error_message(data["error"])
                    combined = f"{message} {code}".lower()
                    if any(k in combined for k in (
                        "insufficient", "quota", "balance", "arrears", "余额", "额度", "欠费",
                    )):
                        raise RuntimeError(f"解题 API 额度或余额不足：{message}")
                    if _is_rate_like(message, code):
                        raise SolverTransientError(f"解题服务繁忙或被限流：{message}")
                    raise RuntimeError(f"解题服务返回错误：{message}")

                choices = data.get("choices") if isinstance(data, dict) else None
                if not isinstance(choices, list) or not choices:
                    raise SolverTransientError(
                        f"解题服务未返回 choices：{_preview(data, 300)}"
                    )
                choice = choices[0] if isinstance(choices[0], dict) else {}
                message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
                content = message.get("content")
                finish_reason = choice.get("finish_reason")

                if not str(content or "").strip():
                    reasoning = message.get("reasoning_content") or message.get("reasoning")
                    if isinstance(reasoning, str) and "{" in reasoning:
                        content = reasoning
                    else:
                        raise SolverTransientError(
                            f"解题服务返回空内容（finish_reason={finish_reason}）：{_preview(data, 300)}"
                        )

                if finish_reason == "length":
                    try:
                        _parse_json(content)
                    except SolverResponseError:
                        if not length_boosted and isinstance(payload.get("max_tokens"), int):
                            payload["max_tokens"] = min(payload["max_tokens"] * 2, 32768)
                            length_boosted = True
                            continue
                        raise SolverTransientError(
                            "解题响应被输出长度上限截断且无法解析，请在配置中调大 max_tokens 后重试"
                        )

                return content

            raise SolverTransientError("解题服务多次调整请求后仍未返回完整答案")

    @staticmethod
    def _agent(cfg: dict, preset: str, network: dict, timeout: float, question: dict, prompt: str):
        if preset == "http_webhook":
            url = (cfg.get("webhook_url") or "").strip()
            if not url:
                raise ValueError("请填写 Agent Webhook 地址（webhook_url）")
            token = (cfg.get("webhook_token") or "").strip()
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            with build_httpx_client(network, timeout) as client:
                response = client.post(url, json={"question": question, "prompt": prompt}, headers=headers)
                response.raise_for_status()
                return response.json()

        if preset not in {"agy_cli", "codex_cli", "dsh_cli", "custom_cli"}:
            raise ValueError(f"不支持的 Agent 预设：{preset}")
        if network.get("mode") == "custom":
            _proxy_url(network)
        env = build_solver_env(network)
        try:
            import certifi

            env.setdefault("SSL_CERT_FILE", certifi.where())
        except Exception:
            pass
        if preset == "agy_cli":
            cmd = (cfg.get("agy_cmd") or "agy").strip()
            model = (cfg.get("agy_model") or "").strip()
            args = [cmd, "--disable-slash-commands"]
            if model:
                args.extend(["--model", model])
            args.extend(["-p", prompt])
            return QuestionSolver._run_cli(args, "", env, timeout)
        if preset == "codex_cli":
            cmd = (cfg.get("codex_cmd") or "codex").strip()
            model = (cfg.get("codex_model") or "").strip()
            with TemporaryDirectory(prefix="quiz-codex-") as folder:
                output = Path(folder) / "answer.json"
                args = [
                    cmd, "exec", "--ignore-user-config", "--skip-git-repo-check",
                    "--ephemeral", "--sandbox", "read-only",
                    "-c", 'model_reasoning_effort="low"',
                    "--output-last-message", str(output),
                ]
                if model:
                    args.extend(["-m", model])
                stdout = QuestionSolver._run_cli([*args, "-"], prompt, env, timeout)
                if output.is_file():
                    try:
                        return _parse_json(output.read_text(encoding="utf-8-sig"))
                    except RuntimeError:
                        pass
                return stdout
        if preset == "dsh_cli":
            base_args = _command(cfg.get("dsh_cmd", "dsh"), "dsh_cmd")
            if len(base_args) == 1 and base_args[0].lower().endswith(("dsh", "dsh.cmd", "dsh.exe")):
                return QuestionSolver._run_cli([*base_args, "headless", prompt], "", env, timeout)
            return QuestionSolver._run_cli(base_args, prompt, env, timeout)
        args = _command(cfg.get("custom_cmd_template", ""), "custom_cmd_template")
        return QuestionSolver._run_cli(args, json.dumps(question, ensure_ascii=False), env, timeout)

    @staticmethod
    def _run_cli(args: list[str], prompt: str, env: dict, timeout: float) -> str:
        result = subprocess.run(
            args, input=prompt, capture_output=True, encoding="utf-8", errors="replace",
            env=env, timeout=timeout,
        )
        if result.returncode:
            raw_err = (result.stderr or result.stdout or "").strip()
            lines = [line.strip() for line in raw_err.splitlines() if line.strip()]
            hint = " | ".join(lines[-2:])[:220] if lines else ""
            suffix = f"：{hint}" if hint else ""
            raise RuntimeError(f"解题 Agent 执行失败，退出码 {result.returncode}{suffix}")
        return result.stdout
