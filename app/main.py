from __future__ import annotations

import asyncio
import base64
import binascii
import os
import platform
import re
import shutil
import sys
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app import STAGE, __version__, knowledge
from app.autopilot import AutoPilot, status_payload as autopilot_status
from app.config import (
    ConfigManager, PROJECT_ROOT, DATA_DIR, is_isolated_profile_dir,
)
from app.interaction_trace import InteractionTrace
from app.db import Database
from app.events import EventBus, redact_log_text
from app.models import (
    BankQuestionCreate, CourseStartRequest, KnowledgeImportPathRequest,
    KnowledgeImportTextRequest, KnowledgeSearchRequest, QuizStartRequest,
)
from app.state import AppState
from app.vision import VisionChannelError, test_vision_channel

STATIC_DIR = PROJECT_ROOT / "static"


def _attach_available_engines(state: AppState) -> None:
    """Auto-wire Stage 1–3 engines as soon as their modules exist."""
    try:
        from app.browser import BrowserManager  # type: ignore

        state.browser_manager = BrowserManager(state.config_mgr, state.bus, state)
    except ImportError:
        pass

    try:
        from app.solver import QuestionSolver  # type: ignore

        state.solver = QuestionSolver(state.db, state.bus)
    except ImportError:
        pass

    try:
        from app.course_engine import CourseEngine  # type: ignore

        if state.browser_manager is not None:
            state.course_engine = CourseEngine(
                state.browser_manager, state.db, state.bus, state,
                solver=state.solver, config_getter=state.config_mgr.get,
            )
    except ImportError:
        pass

    try:
        from app.quiz_engine import QuizEngine  # type: ignore

        if state.browser_manager is not None and state.solver is not None:
            state.quiz_engine = QuizEngine(
                state.browser_manager, state.solver, state.db, state.bus, state
            )
    except ImportError:
        pass

    try:
        from app.review_harvester import ReviewHarvester  # type: ignore

        if state.browser_manager is not None:
            state.review_harvester = ReviewHarvester(
                state.browser_manager, state.db, state.bus, state
            )
    except ImportError:
        pass

    try:
        from app.mastery_engine import MasteryEngine  # type: ignore

        if (
            state.browser_manager is not None
            and state.quiz_engine is not None
            and state.review_harvester is not None
        ):
            state.mastery_engine = MasteryEngine(
                state.browser_manager,
                state.quiz_engine,
                state.review_harvester,
                state.db,
                state.bus,
                state,
            )
    except ImportError:
        pass


# 可以作为「每次任务的网页」的页面类型
TASK_PAGE_KINDS = {"course", "overview", "shared_course", "shared_overview",
                   "fusion_course", "fusion_overview"}


def create_app(
    config_mgr: ConfigManager | None = None,
    db: Database | None = None,
) -> FastAPI:
    cfg_mgr = config_mgr or ConfigManager()
    database = db or Database()
    bus = EventBus(database)
    state = AppState(cfg_mgr, database, bus)
    _attach_available_engines(state)
    if state.mastery_engine is not None:
        saved_entry = state.mastery_engine._saved_entry_url()
        if saved_entry:
            state.update_autopilot({"entry_url": saved_entry})
    autopilot = AutoPilot(state, bus)
    state.autopilot_controller = autopilot
    trace = InteractionTrace(state, DATA_DIR / "traces")
    if state.course_engine is not None:
        state.course_engine.trace = trace

    async def run_without_trace(fn, *args):
        async with trace.lock:
            if trace.handle and trace.mode == "course" and state.snapshot()["engine_state"] in {"IDLE","ERROR"}:
                await trace._collect(True)
            if trace.handle:
                raise HTTPException(status_code=409, detail="记录进行中，请先结束当前任务或停止记录")
            try:
                return await asyncio.to_thread(fn, *args)
            finally:
                if trace.handle:
                    trace.watch()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        loop = asyncio.get_running_loop()
        bus.bind_loop(loop)
        if sys.platform == "win32":
            prev_handler = loop.get_exception_handler()

            def _win_loop_exception_handler(cur_loop, context):
                exc = context.get("exception")
                if isinstance(exc, ConnectionResetError) and getattr(exc, "winerror", None) == 10054:
                    return
                if prev_handler is not None:
                    prev_handler(cur_loop, context)
                else:
                    cur_loop.default_exception_handler(context)

            loop.set_exception_handler(_win_loop_exception_handler)
        bus.log("INFO", "system", f"本地服务已启动（{STAGE} / v{__version__}）")
        autopilot.start()
        yield
        autopilot.shutdown()
        await trace.stop()
        if state.browser_manager is not None:
            try:
                state.request_stop()
            except Exception:
                pass
            try:
                await asyncio.to_thread(state.browser_manager.close)
            except Exception:
                pass

    app = FastAPI(title="慧慧树极简刷课 & 全自动刷题工具", version=__version__, lifespan=lifespan)
    app.state.app_state = state

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            raise HTTPException(status_code=404, detail="static/index.html not found")
        return FileResponse(str(index_file))

    # --------------------------- Health & Status ---------------------------
    @app.post("/api/shutdown")
    async def shutdown() -> Dict[str, Any]:
        """优雅退出：先关浏览器把登录态写盘，再退出进程（停止脚本会先调这个接口）。"""
        bus.log("INFO", "system", "收到停止请求，正在保存登录状态并关闭浏览器…")
        if state.browser_manager is not None:
            try:
                state.request_stop()
                await asyncio.to_thread(state.browser_manager.close)
            except Exception as exc:
                bus.log("WARN", "system", f"关闭浏览器时出错：{exc}")
        bus.log("INFO", "system", "登录状态已保存，服务即将退出")

        def _exit():
            time.sleep(0.4)
            os._exit(0)

        threading.Thread(target=_exit, daemon=True, name="graceful-exit").start()
        return {"ok": True}

    @app.get("/api/health")
    async def health() -> Dict[str, Any]:
        return {
            "ok": True,
            "stage": STAGE,
            "version": __version__,
            "project_root": str(PROJECT_ROOT),
            "modules": {
                "browser": state.browser_manager is not None,
                "course": state.course_engine is not None,
                "solver": state.solver is not None,
                "quiz": state.quiz_engine is not None,
                "review_harvester": state.review_harvester is not None,
                "mastery": state.mastery_engine is not None,
            },
        }

    @app.get("/api/status")
    async def status() -> Dict[str, Any]:
        if state.browser_manager is not None:
            try:
                state.update_browser(state.browser_manager.get_status())
            except Exception:
                pass
        return state.snapshot()

    # ------------------------------ AutoPilot -------------------------------
    @app.get("/api/autopilot")
    async def autopilot_get() -> Dict[str, Any]:
        return autopilot_status(state)

    @app.post("/api/autopilot")
    async def autopilot_set(payload: Dict[str, Any]) -> Dict[str, Any]:
        enabled = bool(payload.get("enabled", True))
        cfg_mgr.update({"autopilot": {"enabled": enabled}})
        state.update_autopilot({"enabled": enabled})
        if enabled:
            state.clear_manual_stop()
        bus.log("INFO", "autopilot",
                "定时接管已开启（需先点「开始」才会动手）" if enabled else "自动巡航已关闭")
        return autopilot_status(state)

    # ------------------------------- Config --------------------------------
    @app.get("/api/config")
    async def get_config() -> Dict[str, Any]:
        return cfg_mgr.get()

    @app.put("/api/config")
    async def put_config(payload: Dict[str, Any]) -> Dict[str, Any]:
        updated = cfg_mgr.update(payload)
        state.update_browser(
            {
                "profile_dir": str(cfg_mgr.resolve_profile_dir(updated)),
                "direct_no_proxy": bool(updated.get("browser", {}).get("direct_no_proxy", True)),
                "doh_enabled": bool(updated.get("browser", {}).get("doh_enabled", False)),
            }
        )
        bus.log("INFO", "system", "配置已保存")
        return updated

    # --------------------------- 移交清理 / 重置 ---------------------------
    @app.post("/api/system/clear-auth")
    async def system_clear_auth(payload: Dict[str, Any] | None = None) -> Dict[str, Any]:
        """停止任务并清除本机登录态：Cookie、localStorage、browser_state.json、独立配置目录。"""
        payload = payload or {}
        wipe_profile = bool(payload.get("wipe_profile", True))

        state.mark_manual_stop()
        state.request_stop(manual=True)

        result: Dict[str, Any] = {
            "ok": True,
            "browser_closed": False,
            "cookie_file_removed": False,
            "profile_removed": False,
            "profile_dir": None,
            "warnings": [],
        }

        browser_manager = state.browser_manager
        if browser_manager is not None:
            try:
                if state.snapshot()["browser"].get("open"):
                    try:
                        await asyncio.to_thread(browser_manager.clear_site_storage)
                    except Exception:
                        pass
                close_status = await asyncio.to_thread(browser_manager.discard_and_close)
                state.update_browser(close_status)
                result["browser_closed"] = True
            except Exception as exc:
                result["warnings"].append(f"关闭浏览器时出错：{exc}")

        cookie_file = DATA_DIR / "browser_state.json"
        try:
            if cookie_file.exists():
                cookie_file.unlink()
                result["cookie_file_removed"] = True
        except OSError as exc:
            result["warnings"].append(f"登录状态文件删除失败：{exc}")

        if wipe_profile:
            profile_dir: Path | None = None
            try:
                candidate = cfg_mgr.resolve_profile_dir(cfg_mgr.get())
                if is_isolated_profile_dir(candidate):
                    profile_dir = candidate
            except Exception:
                profile_dir = None

            if profile_dir is None:
                result["warnings"].append(
                    "当前浏览器目录不是本项目独立配置目录，为避免误删本机 Edge 个人数据，"
                    "未删除整个目录；站点 Cookie 与保存的登录文件已清除。"
                )
            else:
                result["profile_dir"] = str(profile_dir)
                last_error = ""
                for _ in range(6):
                    try:
                        if profile_dir.exists():
                            shutil.rmtree(profile_dir)
                        profile_dir.mkdir(parents=True, exist_ok=True)
                        result["profile_removed"] = True
                        break
                    except OSError as exc:
                        last_error = str(exc)
                        await asyncio.sleep(1)
                if not result["profile_removed"]:
                    result["warnings"].append(
                        f"浏览器配置目录暂时被占用，未能完全删除（{last_error}）。"
                        f"Cookie 已清除；可关闭所有 Edge 窗口后手动删除：{profile_dir}"
                    )

        bus.log("INFO", "system", "已清除本机登录 Cookie 与保存的登录状态")
        return result

    @app.post("/api/system/reset-settings")
    async def system_reset_settings() -> Dict[str, Any]:
        """把 config.json 还原为出厂默认；旧文件自动备份。"""
        updated, backup = cfg_mgr.reset_to_defaults()
        try:
            state.update_browser(
                {
                    "profile_dir": str(cfg_mgr.resolve_profile_dir(updated)),
                    "direct_no_proxy": bool(updated.get("browser", {}).get("direct_no_proxy", True)),
                    "doh_enabled": bool(updated.get("browser", {}).get("doh_enabled", False)),
                }
            )
        except Exception:
            pass
        bus.log("INFO", "system", "设置已恢复为默认值（旧配置已备份）")
        return {
            "ok": True,
            "config": updated,
            "backup": str(backup) if backup else None,
            "restart_recommended": True,
        }

    @app.post("/api/system/clear-records")
    async def system_clear_records(payload: Dict[str, Any] | None = None) -> Dict[str, Any]:
        """清空学习记录、题库、进度、日志数据库与保存的课程入口。"""
        payload = payload or {}
        if not payload.get("confirm"):
            raise HTTPException(status_code=400, detail="缺少二次确认参数 confirm=true")

        engine_state = state.snapshot().get("engine_state", "IDLE")
        if engine_state not in ("IDLE", "ERROR"):
            raise HTTPException(
                status_code=409,
                detail="任务尚未完全停止，请先点「停止」并等待状态回到空闲后再清空记录。",
            )

        counts = await asyncio.to_thread(database.clear_all_personal_data)

        removed_files: list[str] = []
        for name in ("autopilot.json",):
            target = DATA_DIR / name
            try:
                if target.exists():
                    target.unlink()
                    removed_files.append(name)
            except OSError:
                pass

        trace_files = 0
        traces_dir = DATA_DIR / "traces"
        if traces_dir.exists():
            for item in traces_dir.iterdir():
                try:
                    if item.is_file():
                        item.unlink()
                        trace_files += 1
                except OSError:
                    pass

        try:
            state.update_autopilot({"entry_url": ""})
        except Exception:
            pass

        bus.log("INFO", "system", "已清空本机学习记录、题库与保存的课程入口")
        return {
            "ok": True,
            "counts": counts,
            "removed_files": removed_files,
            "trace_files": trace_files,
        }

    # ------------------------------- Browser -------------------------------
    @app.post("/api/browser/open")
    async def browser_open() -> Dict[str, Any]:
        if state.browser_manager is None:
            raise HTTPException(
                status_code=501,
                detail="Stage 1（app/browser.py 常驻直连 Edge 控制器）尚未实现，请先确认进入 Stage 1。",
            )
        try:
            res = await asyncio.to_thread(state.browser_manager.open, cfg_mgr.get())
            state.update_browser(res)
            return res
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/browser/close")
    async def browser_close() -> Dict[str, Any]:
        if state.browser_manager is None:
            raise HTTPException(status_code=501, detail="Stage 1 尚未实现浏览器控制。")
        try:
            state.mark_manual_stop()  # 用户主动关浏览器＝手动停止，自动巡航不再自动重开
            res = await asyncio.to_thread(state.browser_manager.close)
            state.update_browser(res)
            return res
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/browser/detect")
    async def browser_detect() -> Dict[str, Any]:
        if state.browser_manager is None:
            raise HTTPException(status_code=501, detail="Stage 1 尚未实现标签页检测。")
        try:
            res = await asyncio.to_thread(state.browser_manager.detect_active_page)
            state.update_browser(res)
            return res
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ------------------------------- Course --------------------------------
    async def _ensure_browser_for_start() -> None:
        """用户点「开始」时如果 Edge 还没开，就顺手打开一次，省得再点。"""
        if state.browser_manager is None:
            return
        if state.snapshot()["browser"]["open"]:
            return
        try:
            res = await asyncio.to_thread(state.browser_manager.open, cfg_mgr.get())
            state.update_browser(res)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/course/start")
    async def course_start(req: CourseStartRequest | None = None) -> Dict[str, Any]:
        if state.course_engine is None:
            raise HTTPException(
                status_code=501,
                detail="Stage 1（app/course_engine.py 刷课状态机）尚未实现。",
            )
        overrides = req.model_dump(exclude_none=True) if req else {}
        state.arm_autopilot(True)
        await _ensure_browser_for_start()
        try:
            await run_without_trace(state.course_engine.start, cfg_mgr.get(), overrides)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "status": state.snapshot()}

    @app.post("/api/course/pause")
    async def course_pause() -> Dict[str, Any]:
        cur = state.snapshot()["engine_state"]
        if state.mastery_engine is not None and cur == "RUNNING_MASTERY":
            state.mastery_engine.pause()
        elif state.course_engine is not None and cur == "RUNNING_COURSE":
            state.course_engine.pause()
        elif state.quiz_engine is not None and cur == "RUNNING_QUIZ":
            state.quiz_engine.pause()
        else:
            state.request_pause()
        return {"ok": True, "status": state.snapshot()}

    @app.post("/api/course/resume")
    async def course_resume() -> Dict[str, Any]:
        if state.mastery_engine is not None and state.mastery_engine.is_active():
            state.mastery_engine.resume()
        elif state.quiz_engine is not None and state.quiz_engine.is_active():
            state.quiz_engine.resume()
        elif state.course_engine is not None:
            state.course_engine.resume()
        else:
            state.request_resume()
        return {"ok": True, "status": state.snapshot()}

    @app.post("/api/course/stop")
    async def course_stop() -> Dict[str, Any]:
        if state.mastery_engine is not None and state.mastery_engine.is_active():
            state.mastery_engine.stop()
        if state.quiz_engine is not None and state.quiz_engine.is_active():
            state.quiz_engine.stop()
        if state.course_engine is not None:
            state.course_engine.stop()
        state.mark_manual_stop()
        state.request_stop()
        return {"ok": True, "status": state.snapshot()}

    # -------------------------------- Quiz ---------------------------------
    @app.post("/api/quiz/start-single")
    async def quiz_start_single(req: QuizStartRequest | None = None) -> Dict[str, Any]:
        if state.quiz_engine is None:
            raise HTTPException(
                status_code=501,
                detail="Stage 2（app/quiz_engine.py 单卷刷题引擎）尚未实现。",
            )
        overrides = req.model_dump(exclude_none=True) if req else {}
        state.arm_autopilot(True)
        await _ensure_browser_for_start()
        try:
            await run_without_trace(state.quiz_engine.start_single, cfg_mgr.get(), overrides)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "status": state.snapshot()}

    @app.post("/api/quiz/harvest-review")
    async def quiz_harvest_review() -> Dict[str, Any]:
        if state.review_harvester is None:
            raise HTTPException(
                status_code=501,
                detail="Stage 3（app/review_harvester.py 考后解析入库）尚未实现。",
            )
        try:
            res = await run_without_trace(state.review_harvester.harvest_current_review, "", "")
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "result": res, "status": state.snapshot()}

    @app.post("/api/quiz/start-mastery")
    async def quiz_start_mastery(req: QuizStartRequest | None = None) -> Dict[str, Any]:
        if state.mastery_engine is None:
            raise HTTPException(
                status_code=501,
                detail="Stage 3（app/mastery_engine.py 目录掌握度批量刷题）尚未实现。",
            )
        overrides = req.model_dump(exclude_none=True) if req else {}
        state.arm_autopilot(True)
        await _ensure_browser_for_start()
        try:
            await run_without_trace(state.mastery_engine.start, cfg_mgr.get(), overrides)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "status": state.snapshot()}

    @app.post("/api/quiz/task-page")
    async def quiz_task_page() -> Dict[str, Any]:
        """把当前正在看的课程 / 练习页记为「每次任务的网页」（用户在页面上点一下即可）。"""
        if state.browser_manager is None:
            raise HTTPException(status_code=501, detail="Stage 1（浏览器控制）尚未就绪。")
        if not state.snapshot()["browser"]["open"]:
            raise HTTPException(
                status_code=400,
                detail="Edge 还没打开：先点「打开 Edge」并进入你要用的课程页面，再点这个按钮。",
            )
        st = await asyncio.to_thread(state.browser_manager.detect_active_page)
        state.update_browser(st)
        url = str(st.get("active_url") or "")
        kind = str(st.get("page_kind") or "none")
        if not url or kind not in TASK_PAGE_KINDS:
            raise HTTPException(
                status_code=400,
                detail=f"当前页面（{kind}）不是课程页或练习总览页，请切到目标页面后再点一次。",
            )
        if state.mastery_engine is not None:
            state.mastery_engine._save_entry_url(url)
        else:
            state.update_autopilot({"entry_url": url})
        bus.log("INFO", "mastery", f"已把当前页面记为每次任务的网页：{url}")
        return {"ok": True, "url": url}

    @app.post("/api/quiz/pause")
    async def quiz_pause() -> Dict[str, Any]:
        if state.mastery_engine is not None and state.mastery_engine.is_active():
            state.mastery_engine.pause()
        elif state.quiz_engine is not None:
            state.quiz_engine.pause()
        else:
            state.request_pause()
        return {"ok": True, "status": state.snapshot()}

    @app.post("/api/quiz/resume")
    async def quiz_resume() -> Dict[str, Any]:
        if state.mastery_engine is not None and state.mastery_engine.is_active():
            state.mastery_engine.resume()
        elif state.quiz_engine is not None:
            state.quiz_engine.resume()
        else:
            state.request_resume()
        return {"ok": True, "status": state.snapshot()}

    @app.post("/api/quiz/stop")
    async def quiz_stop() -> Dict[str, Any]:
        if state.mastery_engine is not None and state.mastery_engine.is_active():
            state.mastery_engine.stop()
        if state.quiz_engine is not None:
            state.quiz_engine.stop()
        state.mark_manual_stop()
        state.request_stop()
        return {"ok": True, "status": state.snapshot()}

    @app.post("/api/solver/test")
    async def solver_test() -> Dict[str, Any]:
        if state.solver is None:
            raise HTTPException(
                status_code=501,
                detail="Stage 2（app/solver.py API/Agent 双通道解题引擎）尚未实现。",
            )
        sample = {
            "q_type": "single",
            "stem": "水的化学式是？",
            "options": [{"label": "A", "text": "H2O"}, {"label": "B", "text": "CO2"}],
            "blank_count": 0,
            "node_name": "连通性测试",
        }
        try:
            res = await asyncio.to_thread(state.solver.solve, sample, cfg_mgr.get(), False)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "result": res}

    @app.post("/api/solver/test-vision")
    async def solver_test_vision() -> Dict[str, Any]:
        try:
            result = await asyncio.to_thread(test_vision_channel, cfg_mgr.get())
        except VisionChannelError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "result": result}

    # ---------------------------- Bank & Logs ------------------------------
    @app.get("/api/bank/stats")
    async def bank_stats() -> Dict[str, int]:
        return database.bank_stats()

    @app.get("/api/bank/questions")
    async def bank_list(
        q: str = Query(default=""),
        verified_only: bool = Query(default=False),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> Dict[str, Any]:
        items, total = database.list_questions(
            q=q, verified_only=verified_only, limit=limit, offset=offset
        )
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    @app.get("/api/bank/export")
    async def bank_export(verified_only: bool = Query(default=False)) -> Dict[str, Any]:
        items, total = database.list_questions(
            q="", verified_only=verified_only, limit=10000, offset=0
        )
        return {"total": total, "verified_only": verified_only, "items": items}

    @app.post("/api/bank/questions")
    async def bank_add(item: BankQuestionCreate) -> Dict[str, Any]:
        qid = database.upsert_question(
            q_type=item.q_type,
            stem=item.stem,
            options=item.options,
            answers=item.answers,
            answer_texts=item.answer_texts,
            explanation=item.explanation,
            source="manual",
            verified=item.verified,
            course_key=item.course_key,
            node_name=item.node_name,
        )
        bus.emit_status(state.snapshot())
        return {"ok": True, "id": qid}

    @app.delete("/api/bank/questions/{qid}")
    async def bank_delete(qid: int) -> Dict[str, Any]:
        deleted = database.delete_question(qid)
        if not deleted:
            raise HTTPException(status_code=404, detail="题目不存在")
        bus.emit_status(state.snapshot())
        return {"ok": True}

    # ------------------------------- Knowledge -------------------------------
    @app.get("/api/knowledge/stats")
    def knowledge_stats() -> Dict[str, Any]:
        return database.knowledge_stats()

    @app.get("/api/knowledge/docs")
    def knowledge_docs(
        q: str = Query(default=""),
        subject: str = Query(default=""),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> Dict[str, Any]:
        items, total = database.list_knowledge_docs(q=q, subject=subject, limit=limit, offset=offset)
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    @app.post("/api/knowledge/import")
    def knowledge_import(item: KnowledgeImportTextRequest) -> Dict[str, Any]:
        try:
            if item.content_base64 and item.content is not None:
                raise ValueError("请仅提交文字内容或一个文件。")
            data = item.content
            if item.content_base64:
                encoded = item.content_base64
                if len(encoded) > 4 * ((knowledge.MAX_DOCUMENT_BYTES + 2) // 3):
                    raise ValueError(knowledge.SIZE_ERROR)
                try:
                    data = base64.b64decode(encoded, validate=True)
                except (binascii.Error, ValueError) as exc:
                    raise ValueError("文件 Base64 编码无效，请重新选择文件。") from exc
            if data is None:
                raise ValueError("请提交资料内容或选择文件。")
            imported = knowledge.import_document(
                database, title=item.title, subject=item.subject, course_key=item.course_key,
                file_format=item.file_format, data=data,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, **imported}

    @app.post("/api/knowledge/import-path")
    def knowledge_import_path(item: KnowledgeImportPathRequest) -> Dict[str, Any]:
        try:
            path = Path(item.file_path.strip())
            if not path.is_absolute():
                raise ValueError("请输入本机文件绝对路径。")
            file_format = knowledge.file_format_for(path.suffix)
            resolved = path.resolve()
            if resolved in {cfg_mgr.runtime_path.resolve(), database.db_path.resolve()}:
                raise ValueError("不能将运行配置或数据库作为资料导入。")
            data = knowledge.read_document_path(resolved)
            imported = knowledge.import_document(
                database, title=item.title.strip() or path.stem, subject=item.subject,
                course_key=item.course_key, file_format=file_format, data=data,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (OSError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail="无法读取该本机文件，请检查路径和读取权限。") from exc
        return {"ok": True, **imported}

    @app.post("/api/knowledge/search")
    def knowledge_search(item: KnowledgeSearchRequest) -> Dict[str, Any]:
        if not item.stem.strip() and not item.options and not item.node_name.strip():
            raise HTTPException(status_code=400, detail="请输入题干、选项或关键词。")
        config = cfg_mgr.get()
        if item.subject:
            config["knowledge"] = {**(config.get("knowledge") or {}), "subject": item.subject}
        result = knowledge.build_solver_context(database, item.model_dump(), config, bus, preview=True)
        return {"ok": True, **result}

    @app.delete("/api/knowledge/docs/{doc_id}")
    def knowledge_delete(doc_id: int) -> Dict[str, Any]:
        if not database.delete_knowledge_doc(doc_id):
            raise HTTPException(status_code=404, detail="资料不存在。")
        return {"ok": True}

    @app.delete("/api/knowledge/docs")
    def knowledge_clear(subject: str = Query(default="")) -> Dict[str, Any]:
        return {"ok": True, "deleted": database.clear_knowledge_docs(subject)}

    @app.get("/api/logs")
    async def logs(limit: int = Query(default=100, ge=1, le=300)) -> Dict[str, Any]:
        return {"items": bus.get_recent_logs(limit=limit), "log_dir": str(bus.log_dir)}

    @app.get("/api/logs/export")
    async def logs_export() -> PlainTextResponse:
        cfg = cfg_mgr.get()
        snap = state.snapshot()
        solver_cfg = cfg.get("solver", {})
        llm_cfg = solver_cfg.get("llm_api", {})
        vision_cfg = solver_cfg.get("vision") or {}
        if not isinstance(vision_cfg, dict):
            vision_cfg = {}
        agent_cfg = solver_cfg.get("agent", {})
        browser_cfg = cfg.get("browser", {})
        quiz_cfg = cfg.get("quiz", {})
        knowledge_cfg = cfg.get("knowledge")
        if not isinstance(knowledge_cfg, dict):
            knowledge_cfg = {}
        try:
            stats = database.knowledge_stats()
        except Exception:
            stats = {}
        browser_status = snap.get("browser", {})

        def _host_path(url: str) -> str:
            try:
                parts = urlsplit(url)
                return f"{parts.hostname}{parts.path}" if parts.hostname else ""
            except ValueError:
                return ""

        page_host_path = _host_path(browser_status.get("active_url") or "")
        url_pattern = re.compile(r"""https?://[^\s<>"']+|(?<![\w/])/[^\s<>"']*[?#][^\s<>"']+""", re.I)

        def _strip_url_suffix(match: re.Match) -> str:
            url = match[0]
            if url.startswith("/"):
                return re.split(r"[?#]", url, maxsplit=1)[0]
            safe = _host_path(url)
            return f"{url.split('://', 1)[0]}://{safe}" if safe else "[URL 已脱敏]"

        secret_values = [
            str(llm_cfg.get("api_key") or "").strip(),
            str(agent_cfg.get("webhook_token") or "").strip(),
        ]
        secret_values = [s for s in secret_values if len(s) >= 6]
        if vision_key := str(vision_cfg.get("api_key") or "").strip():
            secret_values.append(vision_key)

        def _clean(text: str) -> str:
            out = redact_log_text(url_pattern.sub(_strip_url_suffix, text))
            for sec in secret_values:
                out = out.replace(sec, "***")
            return out

        def _tail(path: Path, max_lines: int) -> str:
            if not path.is_file():
                return "(暂无文件)"
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
                return "\n".join(lines[-max_lines:]) if lines else "(空文件)"
            except OSError as exc:
                return f"(读取失败: {exc})"

        app_log_text = _tail(bus.app_log_path, 400)
        if app_log_text == "(暂无文件)":
            recent = bus.get_recent_logs(limit=300)
            if recent:
                app_log_text = "\n".join(
                    f"[{it.get('ts', '')}] [{it.get('level', 'INFO')}] [{it.get('module', 'app')}] {it.get('message', '')}"
                    for it in recent
                )
        server_log_text = _tail(bus.log_dir / "server.log", 200)

        sections = [
            "==================================================",
            f"智慧树AI助手 诊断日志导出（v{__version__} / {STAGE}）",
            f"导出时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            "==================================================",
            "[系统与运行状态]",
            f"OS: {platform.platform()}",
            f"Python: {sys.version.split()[0]}",
            f"Engine State: {snap.get('engine_state')}",
            f"Page Kind: {browser_status.get('page_kind')}",
            f"Page Host + Path: {page_host_path}",
            f"Knowledge Enabled: {knowledge_cfg.get('enabled', True)} | Subject: {knowledge_cfg.get('subject', 'auto')} | Docs: {stats.get('doc_count', '—')} | Chunks: {stats.get('chunk_count', '—')}",
            f"Profile Mode: {browser_cfg.get('profile_mode')} | Direct: {browser_cfg.get('direct_no_proxy')} | DoH: {browser_cfg.get('doh_enabled')}",
            f"Solver Channel: {solver_cfg.get('channel')} | Model: {llm_cfg.get('model')} | Reasoning: {llm_cfg.get('reasoning_effort')} | Net: {solver_cfg.get('network', {}).get('mode')}",
            f"Vision Enabled: {vision_cfg.get('enabled', False)} | Vision Model: {vision_cfg.get('model', '')}",
            f"Course Auto Popup Quiz: {cfg.get('course', {}).get('auto_answer_popup_quiz', True)}",
            f"Quiz Target: {quiz_cfg.get('mastery_target_pct')}% | Max Retries: {quiz_cfg.get('max_retries_per_node')}",
            "",
            "---------------- logs/app.log (最近 400 行) ----------------",
            app_log_text,
            "",
            "---------------- logs/server.log (最近 200 行) ----------------",
            server_log_text,
            "",
        ]
        body = _clean("\n".join(sections))
        filename = f"zhs_diagnostic_{datetime.now().strftime('%Y-%m-%d_%H%M%S')}.log"
        return PlainTextResponse(
            content=body,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/diagnostics/runs")
    async def run_diagnostics():
        from app.run_report import recent
        return await asyncio.to_thread(recent, database)

    @app.get("/api/trace")
    async def trace_status():
        return trace.status()

    @app.post("/api/trace/start")
    async def trace_start():
        try:
            return await trace.start()
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=409, detail="未连接到可记录的页面，请重新识别课程页") from exc

    @app.post("/api/trace/stop")
    async def trace_stop():
        return await trace.stop()

    @app.get("/api/trace/export")
    async def trace_export():
        async with trace.lock:
            if trace.handle or not trace.events:
                raise HTTPException(status_code=409, detail="请完成记录后再导出")
            return trace.report()

    @app.post("/api/diagnostics/pages")
    async def page_diagnostics() -> Dict[str, Any]:
        from app.page_diagnostics import collect
        manager = state.browser_manager
        if manager is None:
            raise HTTPException(status_code=503, detail="Browser unavailable")
        if state.snapshot()["engine_state"] not in ("IDLE", "ERROR", "WAITING_HUMAN"):
            raise HTTPException(status_code=409, detail="Wait for the current task to finish")
        try:
            return await asyncio.to_thread(manager.run_in_thread, lambda: collect(manager._context))
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/debug/dom-snapshot")
    async def debug_dom_snapshot() -> Dict[str, Any]:
        """Read-only snapshot of active Edge page DOM structure for selector accuracy."""
        if state.browser_manager is None:
            raise HTTPException(status_code=501, detail="BrowserManager 未就绪")

        def _capture() -> Dict[str, Any]:
            st = state.browser_manager._detect_active_page()
            page = state.browser_manager.get_active_page()
            if not st.get("open") or page is None:
                raise RuntimeError("请先打开 Edge 并进入目标页面")
            snap = page.evaluate(
                r"""() => {
                    const vis = el => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0;
                    };
                    const pick = sel => Array.from(document.querySelectorAll(sel))
                        .filter(vis).slice(0, 120)
                        .map(el => ({
                            tag: el.tagName,
                            id: el.id || '',
                            type: el.getAttribute('type') || '',
                            name: el.getAttribute('name') || '',
                            role: el.getAttribute('role') || '',
                            cls: String(el.className || '').slice(0, 140),
                            text: (el.innerText || el.value || el.placeholder || '').replace(/\s+/g, ' ').trim().slice(0, 140),
                            parentCls: String(el.parentElement?.className || '').slice(0, 100),
                            outerHead: el.outerHTML.slice(0, 260)
                        }));
                    return {
                        url: location.href,
                        title: document.title,
                        bodyPreview: (document.body?.innerText || '').slice(0, 2000),
                        questionHtml: (document.querySelector('div.questionContent')?.outerHTML || '').slice(0, 8000),
                        mainHtml: (() => {
                            const target = document.querySelector('.reviewTestOrExam, [class*="point"], [class*="record"], [class*="analysis"], [class*="mastery"], main, #app');
                            if (!target) return '';
                            const clone = target.cloneNode(true);
                            clone.querySelectorAll('script, style, svg, .upLoad').forEach(e => e.remove());
                            return clone.outerHTML.slice(0, 12000);
                        })(),
                        inputs: pick('input, textarea, [contenteditable="true"]'),
                        buttons: pick('button, a, [role="button"], [class*="btn"], [class*="Btn"], [class*="submit"], [class*="next"], [class*="prev"]'),
                        quizNodes: pick('[class*="question"], [class*="topic"], [class*="subject"], [class*="stem"], [class*="option"], [class*="choice"], [class*="answer"], [class*="blank"], [class*="card"], [class*="sheet"], [class*="progress"], [class*="mastery"], [class*="point"], [class*="review"], [class*="analysis"], [class*="parse"], .el-radio, .el-checkbox')
                    };
                }"""
            )
            return {"status": st, "snapshot": snap}

        try:
            return await asyncio.to_thread(state.browser_manager.run_in_thread, _capture)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/debug/quiz-scan-all")
    async def debug_quiz_scan_all() -> Dict[str, Any]:
        """Read-only scan of all open tabs and the currently displayed question only."""
        if state.browser_manager is None:
            raise HTTPException(status_code=501, detail="BrowserManager 未就绪")

        def _scan() -> Dict[str, Any]:
            st = state.browser_manager._detect_active_page()
            ctx = state.browser_manager._context
            if not st.get("open") or ctx is None:
                raise RuntimeError("请先打开 Edge 并进入慧慧树页面")

            tabs: list[Dict[str, Any]] = []
            quiz_questions: list[Dict[str, Any]] = []
            for p in ctx.pages:
                if p.is_closed():
                    continue
                try:
                    u = p.url
                    t = p.title()
                except Exception:
                    continue
                tab_info: Dict[str, Any] = {"url": u, "title": t}
                if "/learnPage/" in u:
                    tab_info["mastery"] = p.evaluate(
                        r"""() => {
                            const out = [];
                            for (const el of document.querySelectorAll('*')) {
                                const txt = (el.innerText || '').trim();
                                if ((txt.includes('掌握度') || txt.includes('去提升')) && txt.length < 120 && el.children.length <= 6) {
                                    out.push({tag: el.tagName, cls: String(el.className || ''), text: txt, html: el.outerHTML.slice(0, 600)});
                                }
                            }
                            return out.slice(0, 12);
                        }"""
                    )
                elif "/point/" in u and "zhihuishu" in u:
                    tab_info["reviewHtml"] = p.evaluate(
                        r"""() => {
                            const body = (document.body?.innerText || '').slice(0, 2500);
                            const clone = (document.querySelector('#app') || document.body).cloneNode(true);
                            clone.querySelectorAll('script, style, svg').forEach(e => e.remove());
                            return {body, html: clone.outerHTML.slice(0, 15000)};
                        }"""
                    )
                elif "studentReviewTestOrExam" in u:
                    total = p.evaluate(
                        r"""() => {
                            const nums = [];
                            for (const s of document.querySelectorAll('span.font-sec-style-node')) {
                                const txt = (s.innerText || '').trim();
                                if (/^\d+$/.test(txt)) nums.push(Number(txt));
                            }
                            return nums;
                        }"""
                    )
                    # Even clicking a number can save an answer. Diagnostics never navigate.
                    tab_info["questionCount"] = len(total)
                    current = p.evaluate("""() => {
                        const qc = document.querySelector('div.questionContent');
                        if (!qc) return null;
                        const clone = qc.cloneNode(true);
                        clone.querySelectorAll('.upLoad, .el-dialog__wrapper, script, style').forEach(e => e.remove());
                        return {title: qc.querySelector('.letterSortNum')?.innerText?.trim() || '',
                                text: (qc.innerText || '').slice(0, 600), html: clone.outerHTML.slice(0, 6000)};
                    }""")
                    if current:
                        quiz_questions.append(current)
                tabs.append(tab_info)
            return {"status": st, "tabs": tabs, "quiz_questions": quiz_questions}

        try:
            return await asyncio.to_thread(state.browser_manager.run_in_thread, _scan)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ------------------------------ WebSocket ------------------------------
    @app.websocket("/ws/events")
    async def ws_events(ws: WebSocket) -> None:
        await bus.register(ws)
        try:
            await ws.send_json({"type": "status", "data": state.snapshot()})
            while True:
                # Keep connection alive; ignore client ping text
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            bus.unregister(ws)

    return app


app = create_app()
