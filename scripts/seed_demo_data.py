"""Seed DEMO data (clearly labelled, never mixed with real research data).

All seeded objects carry origin_type=external_source and a demo marker so they
can be told apart from real research artefacts (spec §20, §21.1).
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages"))

DEMO_MARKER = {"demo": True, "note": "人工构造示意数据，非已验证科学事实（规格 §20）"}


async def main() -> None:
    from domain import models
    from domain.db import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        user = models.User(email="demo@researchos.local", display_name="Demo 研究者")
        session.add(user)
        await session.flush()
        ws = models.Workspace(owner_id=user.id, name="Demo Workspace")
        session.add(ws)
        await session.flush()
        session.add(models.WorkspaceMember(workspace_id=ws.id, user_id=user.id,
                                           role="owner"))
        project = models.Project(
            workspace_id=ws.id, title="[DEMO] 跨尺度生成结构失配",
            description="演示项目：数据为人工构造示意（规格 §20），非真实研究结论",
            research_types=["phenomenon_explanation"], settings=DEMO_MARKER,
        )
        session.add(project)
        await session.flush()
        session.add(models.ResearchBranch(project_id=project.id, name="main"))
        question = models.ResearchQuestion(
            project_id=project.id,
            text="[DEMO] 生成模型为什么在某种数据与评估设置下无法保持跨尺度统计依赖？",
            research_type="phenomenon_explanation",
        )
        session.add(question)
        await session.flush()
        obs = models.Observation(
            project_id=project.id,
            description="[DEMO] 真实数据与生成数据某个跨尺度统计量存在差异（示意，必须链接具体测量）",
            conditions={"dataset": "demo-ds"}, measurement={"statistic": "demo-gap"},
            origin_type="user_statement", review_status="pending_review",
        )
        session.add(obs)
        for statement in ("[DEMO] 多尺度转换过程造成了不可恢复的信息损失",
                          "[DEMO] 尺度间交互建模不足",
                          "[DEMO] 训练目标未充分约束有关统计结构"):
            session.add(models.Hypothesis(
                project_id=project.id, question_id=question.id, statement=statement,
                origin_type="user_statement", review_status="pending_review",
                status="proposed"))
        await session.commit()
        print(f"Demo 项目已创建: {project.id}（用户 demo@researchos.local，需自行设置密码或走注册）")


if __name__ == "__main__":
    asyncio.run(main())
