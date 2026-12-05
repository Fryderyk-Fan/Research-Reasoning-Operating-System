"""Application service facade: the single entry point for CLI, MCP and tests.

All business operations of ResearchOS in plugin mode. Role checks, tenant
scoping, audit and the research gates are enforced here (ADR-09) — hosts and
frontends are replaceable, these rules are not.
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime

from agents.runtime import AgentRunner
from agents.stub_logic import make_responder
from domain import models
from domain.enums import (
    ApprovalStatus,
    ContractStatus,
    ProjectStatus,
    ProtocolStatus,
    RiskLevel,
    RunState,
    WorkflowType,
)
from domain.errors import (
    NotAuthorizedError,
    NotFoundError,
    ResourceConflictError,
    ValidationFailedError,
)
from domain.policies.research_policy import risk_of
from domain.repositories.events import audit, list_events
from domain.schemas.agent_io import ProtocolBody
from experiments.integrity.checks import RunFacts, run_integrity_checks
from experiments.run_service import RunService
from ingestion.pipelines.ingest import IngestionPipeline
from ingestion.sources.external import (
    ArxivResolver,
    DoiResolver,
    OpenAlexClient,
    ResolvedMetadata,
    ZoteroClient,
)
from knowledge.memory import find_prior_failures
from model_gateway.gateway import LocalStubProvider, ModelProvider, build_provider_from_env
from retrieval.embeddings import get_embedding_provider
from retrieval.evidence_bundle.builder import make_bundle_builder
from retrieval.indexers import get_vector_index
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from storage.object_store import ObjectStore, get_object_store
from workflows.engine import (
    WorkflowServices,
    cancel_instance,
    create_instance,
    resume_instance,
    run_instance,
)
from workflows.graphs import register_all as _register_workflows

from appsvc.auth import AuthContext

_register_workflows()


class ResearchOS:
    def __init__(self, session: AsyncSession, auth: AuthContext, *,
                 provider: ModelProvider | None = None,
                 store: ObjectStore | None = None) -> None:
        self.session = session
        self.auth = auth
        self._provider = provider
        self._store = store

    # ------------------------------------------------------------ plumbing
    @property
    def provider(self) -> ModelProvider:
        if self._provider is None:
            provider = build_provider_from_env()
            if isinstance(provider, LocalStubProvider) and provider.responder is None:
                provider.responder = make_responder()
            self._provider = provider
        return self._provider

    @property
    def store(self) -> ObjectStore:
        if self._store is None:
            self._store = get_object_store()
        return self._store

    @property
    def agent_runner(self) -> AgentRunner:
        return AgentRunner(self.session, self.provider)

    @property
    def vector_index(self):
        return get_vector_index(get_embedding_provider())

    @property
    def bundle_builder(self):
        return make_bundle_builder(self.vector_index)

    @property
    def run_service(self) -> RunService:
        return RunService(self.session, self.store)

    def workflow_services(self) -> WorkflowServices:
        return WorkflowServices(session=self.session, extras={
            "agent_runner": self.agent_runner,
            "bundle_builder": self.bundle_builder,
            "run_service": self.run_service,
        })

    async def _audit(self, action: str, resource_kind: str, resource_id: str,
                     old: dict | None = None, new: dict | None = None) -> None:
        await audit(self.session, actor_id=str(self.auth.user.id), action=action,
                    resource_kind=resource_kind, resource_id=resource_id,
                    workspace_id=self.auth.workspace.id,
                    old_refs=old, new_refs=new)

    async def _project(self, project_id: uuid.UUID | str) -> models.Project:
        project = await self.session.get(models.Project, uuid.UUID(str(project_id)))
        if project is None or project.workspace_id != self.auth.workspace.id:
            raise NotFoundError("项目不存在或无权访问", details={"id": str(project_id)})
        return project

    # ------------------------------------------------------------- projects
    async def create_project(self, title: str, description: str = "",
                             research_types: list[str] | None = None) -> dict:
        self.auth.require_write()
        project = models.Project(
            workspace_id=self.auth.workspace.id, title=title,
            description=description, research_types=research_types or [],
            created_by=self.auth.user.id)
        self.session.add(project)
        await self.session.flush()
        self.session.add(models.ResearchBranch(project_id=project.id, name="main"))
        await self.session.flush()
        await self._audit("project_created", "project", str(project.id),
                          new={"project_id": str(project.id)})
        return {"id": str(project.id), "title": project.title,
                "status": project.status}

    async def list_projects(self, q: str | None = None, status: str | None = None,
                            limit: int = 50) -> list[dict]:
        self.auth.require_read()
        stmt = select(models.Project).where(
            models.Project.workspace_id == self.auth.workspace.id)
        if status:
            stmt = stmt.where(models.Project.status == status)
        if q:
            stmt = stmt.where(models.Project.title.ilike(f"%{q}%"))
        stmt = stmt.order_by(models.Project.created_at.desc()).limit(min(limit, 200))
        rows = (await self.session.execute(stmt)).scalars().all()
        return [{"id": str(p.id), "title": p.title, "description": p.description,
                 "status": p.status, "research_types": p.research_types,
                 "created_at": p.created_at.isoformat()} for p in rows]

    async def archive_project(self, project_id) -> dict:
        self.auth.require_write()
        project = await self._project(project_id)
        old = project.status
        project.status = ProjectStatus.ARCHIVED.value
        await self._audit("project_archived", "project", str(project.id),
                          old={"status": old}, new={"status": project.status,
                                                    "project_id": str(project.id)})
        return {"id": str(project.id), "status": project.status}

    async def project_overview(self, project_id) -> dict:
        self.auth.require_read()
        project = await self._project(project_id)
        pid = project.id
        contracts = (await self.session.execute(
            select(models.ResearchContract)
            .where(models.ResearchContract.project_id == pid)
            .order_by(models.ResearchContract.version.desc()))).scalars().all()
        branches = (await self.session.execute(
            select(models.ResearchBranch)
            .where(models.ResearchBranch.project_id == pid))).scalars().all()
        questions = (await self.session.execute(
            select(models.ResearchQuestion)
            .where(models.ResearchQuestion.project_id == pid,
                   models.ResearchQuestion.status.in_(["open", "investigating"]))
        )).scalars().all()
        hypotheses = (await self.session.execute(
            select(models.Hypothesis)
            .where(models.Hypothesis.project_id == pid))).scalars().all()
        pending = (await self.session.execute(
            select(models.ApprovalRequest)
            .where(models.ApprovalRequest.project_id == pid,
                   models.ApprovalRequest.decision == "pending"))).scalars().all()
        running = (await self.session.execute(
            select(models.ExperimentRun)
            .where(models.ExperimentRun.project_id == pid,
                   models.ExperimentRun.state.in_(["queued", "running"])))
        ).scalars().all()
        current = next((c for c in contracts if c.approval_status == "approved"), None)
        return {
            "project": {"id": str(project.id), "title": project.title,
                        "status": project.status,
                        "research_types": project.research_types},
            "contract": {"id": str(current.id), "version": current.version,
                         "title": current.title, "status": current.approval_status,
                         "body": current.body} if current else None,
            "branches": [{"id": str(b.id), "name": b.name, "status": b.status,
                          "parent_id": str(b.parent_id) if b.parent_id else None}
                         for b in branches],
            "open_questions": [{"id": str(q.id), "text": q.text, "status": q.status}
                               for q in questions],
            "hypotheses": [{"id": str(h.id), "statement": h.statement,
                            "status": h.status, "epistemic_status": h.epistemic_status}
                           for h in hypotheses],
            "pending_approvals": [{"id": str(a.id), "action_type": a.action_type,
                                   "risk_level": a.risk_level} for a in pending],
            "active_runs": [{"id": str(r.id), "state": r.state, "backend": r.backend}
                            for r in running],
        }

    async def create_question(self, project_id, text: str,
                              research_type: str = "phenomenon_explanation",
                              branch_id=None) -> dict:
        self.auth.require_write()
        project = await self._project(project_id)
        q = models.ResearchQuestion(
            project_id=project.id,
            branch_id=uuid.UUID(str(branch_id)) if branch_id else None,
            text=text, research_type=research_type, created_by=self.auth.user.id)
        self.session.add(q)
        await self.session.flush()
        return {"id": str(q.id), "text": q.text, "status": q.status}

    async def create_observation(self, project_id, description: str,
                                 conditions: dict | None = None,
                                 measurement: dict | None = None,
                                 branch_id=None) -> dict:
        self.auth.require_write()
        project = await self._project(project_id)
        obs = models.Observation(
            project_id=project.id,
            branch_id=uuid.UUID(str(branch_id)) if branch_id else None,
            description=description, conditions=conditions or {},
            measurement=measurement or {}, origin_type="user_statement",
            review_status="pending_review", created_by=self.auth.user.id)
        self.session.add(obs)
        await self.session.flush()
        return {"id": str(obs.id), "description": obs.description}

    # ------------------------------------------------------------ contracts
    async def create_contract(self, project_id, *, title: str,
                              problem_statement: str = "",
                              research_type: str = "phenomenon_explanation",
                              research_question_id=None,
                              objectives: list | None = None,
                              observations: list | None = None,
                              hypotheses: list | None = None,
                              constraints: dict | None = None,
                              primary_success_criteria: list | None = None,
                              secondary_success_criteria: list | None = None,
                              stop_or_pivot_conditions: list | None = None) -> dict:
        """New draft version; approved versions are never overwritten (§4.2)."""
        self.auth.require_write()
        project = await self._project(project_id)
        max_v = (await self.session.execute(
            select(func.coalesce(func.max(models.ResearchContract.version), 0))
            .where(models.ResearchContract.project_id == project.id))).scalar_one()
        contract = models.ResearchContract(
            project_id=project.id, version=int(max_v) + 1,
            research_question_id=uuid.UUID(str(research_question_id))
            if research_question_id else None,
            title=title, problem_statement=problem_statement,
            research_type=research_type,
            body={"objectives": objectives or [], "observations": observations or [],
                  "hypotheses": hypotheses or [], "constraints": constraints or {},
                  "primary_success_criteria": primary_success_criteria or [],
                  "secondary_success_criteria": secondary_success_criteria or [],
                  "stop_or_pivot_conditions": stop_or_pivot_conditions or []},
            approval_status=ContractStatus.DRAFT.value, created_by=self.auth.user.id)
        self.session.add(contract)
        await self.session.flush()
        await self._audit("contract_drafted", "contract", str(contract.id),
                          new={"version": contract.version,
                               "project_id": str(project.id)})
        return self._contract_out(contract)

    @staticmethod
    def _contract_out(c: models.ResearchContract) -> dict:
        return {"id": str(c.id), "project_id": str(c.project_id),
                "version": c.version, "title": c.title,
                "approval_status": c.approval_status,
                "problem_statement": c.problem_statement, "body": c.body}

    async def list_contracts(self, project_id) -> list[dict]:
        self.auth.require_read()
        project = await self._project(project_id)
        rows = (await self.session.execute(
            select(models.ResearchContract)
            .where(models.ResearchContract.project_id == project.id)
            .order_by(models.ResearchContract.version.desc()))).scalars().all()
        return [self._contract_out(c) for c in rows]

    async def get_contract(self, contract_id) -> dict:
        self.auth.require_read()
        c = await self.session.get(models.ResearchContract, uuid.UUID(str(contract_id)))
        if c is None:
            raise NotFoundError("Contract 不存在")
        await self._project(c.project_id)
        return self._contract_out(c)

    async def submit_contract_review(self, contract_id) -> dict:
        self.auth.require_write()
        c = await self.session.get(models.ResearchContract, uuid.UUID(str(contract_id)))
        if c is None:
            raise NotFoundError("Contract 不存在")
        await self._project(c.project_id)
        if c.approval_status != ContractStatus.DRAFT.value:
            raise ResourceConflictError(f"当前状态 {c.approval_status} 不能提交审批")
        c.approval_status = ContractStatus.PENDING_REVIEW.value
        approval = models.ApprovalRequest(
            workspace_id=self.auth.workspace.id, project_id=c.project_id,
            action_type="contract_approval", risk_level="R1",
            requested_by=str(self.auth.user.id),
            reason=f"Research Contract v{c.version} 待确认",
            context={"contract_id": str(c.id), "version": c.version,
                     "title": c.title, "project_id": str(c.project_id)})
        self.session.add(approval)
        await self.session.flush()
        return {"approval_id": str(approval.id), "contract_id": str(c.id)}

    async def approve_contract(self, contract_id) -> dict:
        self.auth.require_approver()
        c = await self.session.get(models.ResearchContract, uuid.UUID(str(contract_id)))
        if c is None:
            raise NotFoundError("Contract 不存在")
        await self._project(c.project_id)
        if c.approval_status not in (ContractStatus.PENDING_REVIEW.value,
                                     ContractStatus.DRAFT.value):
            raise ResourceConflictError(f"状态 {c.approval_status} 不能批准")
        prior = (await self.session.execute(
            select(models.ResearchContract)
            .where(models.ResearchContract.project_id == c.project_id,
                   models.ResearchContract.approval_status == ContractStatus.APPROVED.value,
                   models.ResearchContract.id != c.id))).scalars().all()
        for old in prior:
            old.approval_status = ContractStatus.SUPERSEDED.value
            c.supersedes_id = c.supersedes_id or old.id
        c.approval_status = ContractStatus.APPROVED.value
        c.approved_by = self.auth.user.id
        c.approved_at = datetime.now(UTC)
        await self._audit("contract_approved", "contract", str(c.id),
                          new={"version": c.version, "project_id": str(c.project_id),
                               "superseded": [str(o.id) for o in prior]})
        await self.session.flush()
        return self._contract_out(c)

    async def diff_contracts(self, a_id, b_id) -> dict:
        self.auth.require_read()
        a = await self.session.get(models.ResearchContract, uuid.UUID(str(a_id)))
        b = await self.session.get(models.ResearchContract, uuid.UUID(str(b_id)))
        if a is None or b is None:
            raise NotFoundError("Contract 不存在")
        await self._project(a.project_id)
        changed = {k: {"from": a.body.get(k), "to": b.body.get(k)}
                   for k in sorted(set(a.body) | set(b.body))
                   if a.body.get(k) != b.body.get(k)}
        if a.problem_statement != b.problem_statement:
            changed["problem_statement"] = {"from": a.problem_statement,
                                            "to": b.problem_statement}
        return {"from_version": a.version, "to_version": b.version, "changed": changed}

    # ------------------------------------------------------------- branches
    async def list_branches(self, project_id) -> list[dict]:
        self.auth.require_read()
        project = await self._project(project_id)
        rows = (await self.session.execute(
            select(models.ResearchBranch)
            .where(models.ResearchBranch.project_id == project.id)
            .order_by(models.ResearchBranch.created_at))).scalars().all()
        return [{"id": str(b.id), "name": b.name, "status": b.status,
                 "parent_id": str(b.parent_id) if b.parent_id else None,
                 "status_reason": b.status_reason,
                 "reopen_conditions": b.reopen_conditions} for b in rows]

    async def create_branch(self, project_id, name: str, parent_id=None,
                            root_question_id=None,
                            base_contract_version: int | None = None) -> dict:
        self.auth.require_write()
        project = await self._project(project_id)
        if parent_id:
            parent = await self.session.get(models.ResearchBranch,
                                            uuid.UUID(str(parent_id)))
            if parent is None or parent.project_id != project.id:
                raise NotFoundError("父分支不存在")
        branch = models.ResearchBranch(
            project_id=project.id,
            parent_id=uuid.UUID(str(parent_id)) if parent_id else None,
            root_question_id=uuid.UUID(str(root_question_id))
            if root_question_id else None,
            base_contract_version=base_contract_version, name=name)
        self.session.add(branch)
        await self.session.flush()
        await self._audit("branch_forked", "branch", str(branch.id),
                          new={"project_id": str(project.id),
                               "parent_id": str(parent_id) if parent_id else None})
        return {"id": str(branch.id), "name": branch.name, "status": branch.status}

    async def set_branch_status(self, branch_id, status: str, reason: str = "",
                                reopen_conditions: list | None = None) -> dict:
        """Abandoning a branch keeps failure reasons and reopen conditions (§4.3)."""
        self.auth.require_write()
        branch = await self.session.get(models.ResearchBranch, uuid.UUID(str(branch_id)))
        if branch is None:
            raise NotFoundError("分支不存在")
        await self._project(branch.project_id)
        if status not in ("suspended", "rejected_with_scope", "archived", "active"):
            raise ResourceConflictError(f"非法分支状态: {status}")
        old = branch.status
        branch.status = status
        branch.status_reason = reason
        branch.reopen_conditions = reopen_conditions or []
        await self._audit("branch_status_changed", "branch", str(branch.id),
                          old={"status": old},
                          new={"status": status, "reason": reason,
                               "project_id": str(branch.project_id)})
        return {"id": str(branch.id), "status": branch.status}

    async def propose_merge(self, target_branch_id, source_branch_id,
                            rationale: str = "",
                            conflict_resolution: list | None = None) -> dict:
        """Merge never overwrites: records a review decision + approval (§4.3)."""
        self.auth.require_write()
        target = await self.session.get(models.ResearchBranch,
                                        uuid.UUID(str(target_branch_id)))
        if target is None:
            raise NotFoundError("目标分支不存在")
        project = await self._project(target.project_id)
        source = await self.session.get(models.ResearchBranch,
                                        uuid.UUID(str(source_branch_id)))
        if source is None or source.project_id != project.id:
            raise NotFoundError("源分支不存在")
        conflicts = conflict_resolution or []
        decision = models.Decision(
            project_id=project.id, branch_id=target.id,
            subject=f"合并分支 {source.name} -> {target.name}",
            options=["合并", "保持独立", "放弃源分支"], choice="待人工审查",
            rationale=rationale, actor_id=self.auth.user.id,
            status="pending_review",
            unresolved_risks=[c.get("description", "") for c in conflicts])
        self.session.add(decision)
        await self.session.flush()
        approval = models.ApprovalRequest(
            workspace_id=self.auth.workspace.id, project_id=project.id,
            action_type="branch_merge", risk_level="R2",
            requested_by=str(self.auth.user.id),
            reason=f"分支合并审查: {source.name} -> {target.name}",
            context={"decision_id": str(decision.id),
                     "source_branch_id": str(source.id),
                     "target_branch_id": str(target.id), "conflicts": conflicts,
                     "project_id": str(project.id)})
        self.session.add(approval)
        await self.session.flush()
        return {"decision_id": str(decision.id), "approval_id": str(approval.id),
                "status": "pending_review"}

    # ---------------------------------------------------- documents/evidence
    async def import_pdf(self, data: bytes, filename: str,
                         metadata: dict | None = None) -> dict:
        self.auth.require_write()
        if not data.startswith(b"%PDF"):
            raise ValidationFailedError("文件内容不是有效 PDF（magic bytes 校验失败）")
        meta = None
        if metadata:
            meta = ResolvedMetadata(
                title=metadata.get("title", ""), authors=metadata.get("authors", []),
                year=metadata.get("year"), venue=metadata.get("venue"),
                doi=metadata.get("doi"), arxiv_id=metadata.get("arxiv_id"),
                abstract=metadata.get("abstract", ""),
                source=metadata.get("source", "user_supplied"))
        pipeline = IngestionPipeline(
            self.session, object_store=self.store,
            vector_index=self.vector_index, agent_runner=self.agent_runner)
        job = await pipeline.start_pdf_import(
            workspace_id=self.auth.workspace.id, file_bytes=data,
            filename=filename, metadata=meta)
        await self._audit("document_imported", "ingestion_job", str(job.id),
                          new={"filename": filename})
        return {"job_id": str(job.id), "status": job.stage_status,
                "stage": job.pipeline_stage,
                "document_id": str(job.document_id) if job.document_id else None,
                "paper_id": str(job.paper_id) if job.paper_id else None}

    async def resolve_identifier(self, doi: str | None = None,
                                 arxiv_id: str | None = None) -> dict:
        self.auth.require_write()
        if doi:
            meta = await DoiResolver().resolve(doi)
        elif arxiv_id:
            meta = await ArxivResolver().resolve(arxiv_id)
        else:
            raise ValidationFailedError("需要提供 doi 或 arxiv_id")
        pipeline = IngestionPipeline(
            self.session, object_store=self.store,
            vector_index=self.vector_index, agent_runner=self.agent_runner)
        paper = await pipeline._upsert_paper(self.auth.workspace.id, meta)
        await self.session.flush()
        return {"paper_id": str(paper.id), "title": paper.title, "doi": paper.doi,
                "arxiv_id": paper.arxiv_id,
                "full_text_available": paper.full_text_available,
                "note": "元数据已入库；全文需另行导入 PDF"}

    async def zotero_sync(self, since_version: int = 0) -> dict:
        self.auth.require_write()
        client = ZoteroClient()
        items = await client.list_items(since_version=since_version)
        pipeline = IngestionPipeline(
            self.session, object_store=self.store,
            vector_index=self.vector_index, agent_runner=self.agent_runner)
        imported = skipped = 0
        for item in items:
            meta = ZoteroClient.to_metadata(item)
            if not meta.title:
                skipped += 1
                continue
            await pipeline._upsert_paper(self.auth.workspace.id, meta)
            imported += 1
        return {"imported": imported, "skipped": skipped,
                "note": "仅元数据同步；附件导入需逐项授权"}

    async def external_search(self, q: str, limit: int = 10) -> dict:
        self.auth.require_read()
        results = await OpenAlexClient().search_works(q, limit=limit)
        return {"results": [{"title": r.title, "authors": r.authors,
                             "year": r.year, "doi": r.doi,
                             "abstract": r.abstract[:500], "source": "openalex",
                             "status": "external_unverified"} for r in results],
                "note": "外部结果未入库；需导入并核验后才能作为证据引用"}

    async def document_spans(self, document_id, page: int | None = None,
                             q: str | None = None, limit: int = 200) -> list[dict]:
        self.auth.require_read()
        doc = await self.session.get(models.Document, uuid.UUID(str(document_id)))
        if doc is None or doc.workspace_id != self.auth.workspace.id:
            raise NotFoundError("文档不存在或无权访问")
        stmt = select(models.DocumentSpan).where(
            models.DocumentSpan.document_id == doc.id)
        if page is not None:
            stmt = stmt.where(models.DocumentSpan.page == page)
        if q:
            stmt = stmt.where(models.DocumentSpan.text.ilike(f"%{q}%"))
        stmt = stmt.order_by(models.DocumentSpan.page,
                             models.DocumentSpan.start_offset).limit(min(limit, 1000))
        spans = (await self.session.execute(stmt)).scalars().all()
        return [{"id": str(s.id), "page": s.page, "section": s.section,
                 "span_kind": s.span_kind, "start_offset": s.start_offset,
                 "end_offset": s.end_offset, "text": s.text,
                 "parse_quality": s.parse_quality} for s in spans]

    async def list_papers(self, q: str | None = None, limit: int = 50) -> list[dict]:
        self.auth.require_read()
        stmt = select(models.Paper).where(
            models.Paper.workspace_id == self.auth.workspace.id)
        if q:
            stmt = stmt.where(models.Paper.title.ilike(f"%{q}%"))
        stmt = stmt.order_by(models.Paper.created_at.desc()).limit(min(limit, 200))
        rows = (await self.session.execute(stmt)).scalars().all()
        return [{"id": str(p.id), "title": p.title, "authors": p.authors,
                 "year": p.year, "venue": p.venue, "doi": p.doi,
                 "arxiv_id": p.arxiv_id,
                 "full_text_available": p.full_text_available,
                 "extraction_status": p.extraction_status} for p in rows]

    async def paper_detail(self, paper_id) -> dict:
        self.auth.require_read()
        paper = await self.session.get(models.Paper, uuid.UUID(str(paper_id)))
        if paper is None or paper.workspace_id != self.auth.workspace.id:
            raise NotFoundError("论文不存在或无权访问")
        methods = (await self.session.execute(
            select(models.Method).where(models.Method.paper_id == paper.id))
        ).scalars().all()
        assumptions = (await self.session.execute(
            select(models.Assumption).where(models.Assumption.paper_id == paper.id))
        ).scalars().all()
        return {"id": str(paper.id), "title": paper.title, "authors": paper.authors,
                "year": paper.year, "venue": paper.venue, "doi": paper.doi,
                "arxiv_id": paper.arxiv_id, "abstract": paper.abstract,
                "full_text_available": paper.full_text_available,
                "extraction": paper.extraction,
                "extraction_status": paper.extraction_status,
                "document_id": str(paper.document_id) if paper.document_id else None,
                "methods": [{"id": str(m.id), "name": m.name,
                             "mechanism": m.mechanism,
                             "source_refs": m.source_refs} for m in methods],
                "assumptions": [{"id": str(a.id), "text": a.text,
                                 "explicitness": a.explicitness,
                                 "support_status": a.support_status}
                                for a in assumptions]}

    async def search_evidence(self, query: str, project_id=None,
                              scope: dict | None = None, limit: int = 12) -> dict:
        self.auth.require_read()
        pid = None
        if project_id:
            pid = (await self._project(project_id)).id
        bundle = await self.bundle_builder.build(
            self.session, workspace_id=self.auth.workspace.id, query=query,
            project_id=pid,
            scope=scope or {"local": True, "external": False, "experiments": True},
            limit=limit)
        return bundle.model_dump(mode="json")

    async def get_evidence(self, evidence_id) -> dict:
        self.auth.require_read()
        eid = uuid.UUID(str(evidence_id))
        ev = await self.session.get(models.Evidence, eid)
        if ev is not None:
            doc_id = ev.locator.get("document_id")
            if doc_id:
                doc = await self.session.get(models.Document, uuid.UUID(doc_id))
                if doc is None or doc.workspace_id != self.auth.workspace.id:
                    raise NotFoundError("证据不存在或无权访问")
            return {"id": str(ev.id), "source_kind": ev.source_kind,
                    "source_id": ev.source_id, "locator": ev.locator,
                    "evidence_type": ev.evidence_type, "summary": ev.summary,
                    "origin_type": ev.origin_type, "review_status": ev.review_status}
        span = await self.session.get(models.DocumentSpan, eid)
        if span is None:
            raise NotFoundError("证据不存在")
        doc = await self.session.get(models.Document, span.document_id)
        if doc is None or doc.workspace_id != self.auth.workspace.id:
            raise NotFoundError("证据不存在或无权访问")
        return {"id": str(span.id), "source_kind": "paper_span",
                "locator": {"document_id": str(span.document_id), "page": span.page,
                            "section": span.section,
                            "start_offset": span.start_offset,
                            "end_offset": span.end_offset},
                "text": span.text, "parse_quality": span.parse_quality}

    async def project_graph(self, project_id, branch_id=None,
                            kinds: str | None = None, limit: int = 300) -> dict:
        self.auth.require_read()
        project = await self._project(project_id)
        pid = project.id
        nodes: list[dict] = []
        edges: list[dict] = []

        def add(kind, nid, label, status, extra=None):
            nodes.append({"id": f"{kind}:{nid}", "kind": kind,
                          "label": str(label)[:120], "status": status,
                          **(extra or {})})

        for q in (await self.session.execute(select(models.ResearchQuestion).where(
                models.ResearchQuestion.project_id == pid))).scalars().all():
            add("question", q.id, q.text, q.status)
        for o in (await self.session.execute(select(models.Observation).where(
                models.Observation.project_id == pid))).scalars().all():
            add("observation", o.id, o.description, o.review_status)
        hyp_stmt = select(models.Hypothesis).where(
            models.Hypothesis.project_id == pid)
        if branch_id:
            hyp_stmt = hyp_stmt.where(
                models.Hypothesis.branch_id == uuid.UUID(str(branch_id)))
        for h in (await self.session.execute(hyp_stmt.limit(limit))).scalars().all():
            add("hypothesis", h.id, h.statement, h.status,
                {"epistemic_status": h.epistemic_status})
            if h.question_id:
                edges.append({"from": f"question:{h.question_id}",
                              "to": f"hypothesis:{h.id}", "relation": "asks"})
        for c in (await self.session.execute(select(models.Claim).where(
                models.Claim.project_id == pid).limit(limit))).scalars().all():
            add("claim", c.id, c.statement, c.epistemic_status,
                {"review_status": c.review_status})
        links = (await self.session.execute(
            select(models.ClaimEvidenceLink)
            .join(models.Claim, models.Claim.id == models.ClaimEvidenceLink.claim_id)
            .where(models.Claim.project_id == pid).limit(limit))).scalars().all()
        for link in links:
            edges.append({"from": f"evidence:{link.evidence_id}",
                          "to": f"claim:{link.claim_id}", "relation": link.relation})
            ev = await self.session.get(models.Evidence, link.evidence_id)
            if ev is not None:
                add("evidence", ev.id, ev.summary or ev.source_kind,
                    ev.review_status, {"locator": ev.locator})
        for p in (await self.session.execute(select(models.ExperimentProtocol).where(
                models.ExperimentProtocol.project_id == pid))).scalars().all():
            add("protocol", p.id, f"{p.protocol_key} v{p.version}", p.status)
            for hid in p.hypothesis_ids:
                edges.append({"from": f"hypothesis:{hid}", "to": f"protocol:{p.id}",
                              "relation": "tested_by"})
        for r in (await self.session.execute(select(models.ExperimentRun).where(
                models.ExperimentRun.project_id == pid).limit(limit))
                  ).scalars().all():
            add("run", r.id, f"run {str(r.id)[:8]} seed={r.seed}", r.state)
            edges.append({"from": f"protocol:{r.protocol_id}", "to": f"run:{r.id}",
                          "relation": "executed_as"})
        for f in (await self.session.execute(select(models.FailureCase).where(
                models.FailureCase.project_id == pid))).scalars().all():
            add("failure", f.id, f.observed_behavior, f.status)
            if f.hypothesis_id:
                edges.append({"from": f"hypothesis:{f.hypothesis_id}",
                              "to": f"failure:{f.id}", "relation": "failed_as"})
        for d in (await self.session.execute(select(models.Decision).where(
                models.Decision.project_id == pid).limit(limit))).scalars().all():
            add("decision", d.id, f"{d.subject} -> {d.choice}", d.status)
        if kinds:
            keep = set(kinds.split(","))
            nodes = [n for n in nodes if n["kind"] in keep]
            ids = {n["id"] for n in nodes}
            edges = [e for e in edges if e["from"] in ids and e["to"] in ids]
        return {"nodes": nodes[:limit], "edges": edges[: limit * 2],
                "truncated": len(nodes) > limit}

    # --------------------------------------------------------------- claims
    async def create_claim(self, project_id=None, *, statement: str,
                           claim_type: str = "empirical",
                           origin_type: str = "user_statement",
                           scope: dict | None = None,
                           evidence_links: list | None = None) -> dict:
        self.auth.require_write()
        pid = (await self._project(project_id)).id if project_id else None
        claim = models.Claim(
            project_id=pid, statement=statement, claim_type=claim_type,
            origin_type=origin_type, epistemic_status="unverified",
            review_status="pending_review", scope=scope or {},
            created_by=self.auth.user.id)
        self.session.add(claim)
        await self.session.flush()
        for link in evidence_links or []:
            ev = await self.session.get(models.Evidence,
                                        uuid.UUID(str(link["evidence_id"])))
            if ev is None:
                raise ValidationFailedError(f"证据不存在: {link['evidence_id']}")
            self.session.add(models.ClaimEvidenceLink(
                claim_id=claim.id, evidence_id=ev.id,
                relation=link.get("relation", "mentions"),
                rationale=link.get("rationale", ""),
                review_status="pending_review"))
        await self.session.flush()
        await self._audit("claim_created", "claim", str(claim.id),
                          new={"project_id": str(pid) if pid else None})
        return {"id": str(claim.id), "epistemic_status": claim.epistemic_status,
                "review_status": claim.review_status}

    async def review_claim(self, claim_id, action: str,
                           epistemic_status: str | None = None,
                           rationale: str = "") -> dict:
        """Machine-extracted claims cannot self-promote; scopeless invalidation
        is refused (§19.4 invariants)."""
        self.auth.require_approver()
        claim = await self.session.get(models.Claim, uuid.UUID(str(claim_id)))
        if claim is None:
            raise NotFoundError("Claim 不存在")
        if claim.project_id:
            await self._project(claim.project_id)
        old = {"review_status": claim.review_status,
               "epistemic_status": claim.epistemic_status}
        if action == "verify":
            links = (await self.session.execute(
                select(models.ClaimEvidenceLink)
                .where(models.ClaimEvidenceLink.claim_id == claim.id))
            ).scalars().all()
            if not links and claim.origin_type != "user_statement":
                raise ValidationFailedError(
                    "缺少可定位证据的 Claim 不能标记为已验证（§19.4 不变量）",
                    suggested_action="attach_evidence_links")
            claim.review_status = "human_verified"
        elif action == "reject":
            claim.review_status = "rejected"
        elif action == "update_status":
            from domain.enums import EpistemicStatus

            if epistemic_status not in {e.value for e in EpistemicStatus}:
                raise ValidationFailedError(f"非法认识状态: {epistemic_status}")
            if epistemic_status in ("invalidated_in_scope",
                                    "empirically_supported") \
                    and not (claim.scope or rationale):
                raise ValidationFailedError(
                    "状态更新需要限定范围或理由；不允许无范围的普适判定")
            claim.epistemic_status = epistemic_status
            claim.version += 1
        else:
            raise ValidationFailedError(f"未知审核动作: {action}")
        await self._audit("claim_reviewed", "claim", str(claim.id), old=old,
                          new={"review_status": claim.review_status,
                               "epistemic_status": claim.epistemic_status,
                               "rationale": rationale,
                               "project_id": str(claim.project_id)})
        return {"id": str(claim.id), "review_status": claim.review_status,
                "epistemic_status": claim.epistemic_status, "version": claim.version}

    async def list_claims(self, project_id=None, epistemic_status=None,
                          review_status=None, limit: int = 50) -> list[dict]:
        self.auth.require_read()
        if project_id:
            project = await self._project(project_id)
            stmt = select(models.Claim).where(models.Claim.project_id == project.id)
        else:
            stmt = select(models.Claim).where(models.Claim.project_id.in_(
                select(models.Project.id).where(
                    models.Project.workspace_id == self.auth.workspace.id)))
        if epistemic_status:
            stmt = stmt.where(models.Claim.epistemic_status == epistemic_status)
        if review_status:
            stmt = stmt.where(models.Claim.review_status == review_status)
        stmt = stmt.order_by(models.Claim.created_at.desc()).limit(min(limit, 200))
        rows = (await self.session.execute(stmt)).scalars().all()
        return [{"id": str(c.id), "statement": c.statement,
                 "claim_type": c.claim_type, "origin_type": c.origin_type,
                 "epistemic_status": c.epistemic_status,
                 "review_status": c.review_status, "scope": c.scope,
                 "source_refs": c.source_refs, "version": c.version} for c in rows]

    async def claim_evidence(self, claim_id) -> list[dict]:
        self.auth.require_read()
        claim = await self.session.get(models.Claim, uuid.UUID(str(claim_id)))
        if claim is None:
            raise NotFoundError("Claim 不存在")
        if claim.project_id:
            await self._project(claim.project_id)
        rows = (await self.session.execute(
            select(models.ClaimEvidenceLink, models.Evidence)
            .join(models.Evidence,
                  models.Evidence.id == models.ClaimEvidenceLink.evidence_id)
            .where(models.ClaimEvidenceLink.claim_id == claim.id))).all()
        return [{"relation": link.relation, "rationale": link.rationale,
                 "review_status": link.review_status,
                 "evidence": {"id": str(ev.id), "locator": ev.locator,
                              "summary": ev.summary,
                              "origin_type": ev.origin_type}}
                for link, ev in rows]

    # ------------------------------------------------------------ workflows
    async def start_workflow(self, workflow_type: str, project_id, context: dict,
                             branch_id=None,
                             idempotency_key: str | None = None) -> dict:
        self.auth.require_write()
        project = await self._project(project_id)
        context = {**context, "project_id": str(project.id),
                   "workspace_id": str(self.auth.workspace.id),
                   "created_by": str(self.auth.user.id)}
        instance = await create_instance(
            self.session, workflow_type=workflow_type, project_id=project.id,
            branch_id=uuid.UUID(str(branch_id)) if branch_id else None,
            context=context, created_by=self.auth.user.id,
            idempotency_key=idempotency_key)
        context["workflow_id"] = str(instance.id)
        instance.context = {**context}  # fresh dict: JSONB identity-map safety
        await self.session.flush()
        await run_instance(self.session, instance.id, self.workflow_services())
        await self.session.refresh(instance)
        return self._wf_ref(instance)

    @staticmethod
    def _wf_ref(wf: models.WorkflowInstance) -> dict:
        return {"workflow_id": str(wf.id), "state": wf.status,
                "research_state": wf.research_state,
                "current_node": wf.current_node, "error": wf.error}

    async def start_idea_audit(self, project_id, observed_problem: str,
                               proposed_method: str | None = None,
                               proposed_method_mechanism: str = "",
                               observation_measurement: dict | None = None,
                               observation_conditions: dict | None = None,
                               question_id=None, theory_checks: list | None = None,
                               retrieval_scope: dict | None = None,
                               branch_id=None,
                               idempotency_key: str | None = None) -> dict:
        return await self.start_workflow(
            WorkflowType.IDEA_AUDIT.value, project_id,
            {"task_prefix": f"idea_{uuid.uuid4().hex[:6]}",
             "proposal_id": f"pa_{uuid.uuid4().hex[:8]}",
             "observed_problem": observed_problem,
             "proposed_method": proposed_method,
             "proposed_method_mechanism": proposed_method_mechanism,
             "observation_measurement": observation_measurement or {},
             "observation_conditions": observation_conditions or {},
             "question_id": str(question_id) if question_id else None,
             "theory_checks": theory_checks or [],
             "retrieval_scope": retrieval_scope
             or {"local": True, "external": False, "experiments": True}},
            branch_id=branch_id, idempotency_key=idempotency_key)

    async def start_theory_investigation(self, project_id, statement: str,
                                         hypothesis_id=None,
                                         theory_checks: list | None = None,
                                         branch_id=None,
                                         idempotency_key=None) -> dict:
        return await self.start_workflow(
            WorkflowType.THEORY_INVESTIGATION.value, project_id,
            {"task_prefix": f"theory_{uuid.uuid4().hex[:6]}",
             "observed_problem": statement,
             "hypothesis_ids": [str(hypothesis_id)] if hypothesis_id else [],
             "theory_checks": theory_checks or [{"kind": "aliasing_demo"}]},
            branch_id=branch_id, idempotency_key=idempotency_key)

    async def start_experiment_design(self, project_id,
                                      hypothesis_ids: list | None = None,
                                      research_purpose: str = "",
                                      experiment_mode: str = "exploratory",
                                      constraints: dict | None = None,
                                      repository_id: str | None = None,
                                      command_template: list | None = None,
                                      contract_version: int | None = None,
                                      branch_id=None, idempotency_key=None) -> dict:
        return await self.start_workflow(
            WorkflowType.EXPERIMENT_DESIGN.value, project_id,
            {"task_prefix": f"design_{uuid.uuid4().hex[:6]}",
             "hypothesis_ids": [str(h) for h in (hypothesis_ids or [])],
             "research_purpose": research_purpose,
             "experiment_mode": experiment_mode,
             "constraints": constraints or {},
             "repository_id": repository_id,
             "command_template": command_template or [],
             "contract_version": contract_version},
            branch_id=branch_id, idempotency_key=idempotency_key)

    async def start_execution(self, project_id, protocol_id, protocol_version: int,
                              working_directory: str = "",
                              command: list | None = None, backend: str = "local",
                              seeds: list | None = None,
                              sanity_check_command: list | None = None,
                              run_config: dict | None = None,
                              hypothesis_ids: list | None = None,
                              run_timeout: int = 3600,
                              branch_id=None, idempotency_key=None) -> dict:
        """Protocol-gated execution. Remote backends require a prior approved
        R3 approval bound to the protocol."""
        self.auth.require_write()
        project = await self._project(project_id)
        if risk_of("remote_gpu_job" if backend in ("ssh", "slurm")
                   else "local_sandbox_run") == RiskLevel.R3:
            rows = (await self.session.execute(
                select(models.ApprovalRequest).where(
                    models.ApprovalRequest.project_id == project.id,
                    models.ApprovalRequest.action_type == "remote_gpu_job",
                    models.ApprovalRequest.decision == "approved"))).scalars().all()
            if not any(r.context.get("protocol_id") == str(protocol_id)
                       for r in rows):
                raise NotAuthorizedError(
                    "远程 GPU 作业需要显式审批（R3）；请先创建审批请求",
                    suggested_action="create_approval_request")
        return await self.start_workflow(
            WorkflowType.EXPERIMENT_EXECUTION.value, project.id,
            {"task_prefix": f"exec_{uuid.uuid4().hex[:6]}",
             "protocol_id": str(protocol_id),
             "protocol_version": protocol_version,
             "working_directory": working_directory,
             "command": command, "backend": backend, "seeds": seeds,
             "sanity_check_command": sanity_check_command,
             "run_config": run_config or {},
             "hypothesis_ids": [str(h) for h in (hypothesis_ids or [])],
             "run_group_id": f"group_{uuid.uuid4().hex[:8]}",
             "run_timeout": run_timeout},
            branch_id=branch_id, idempotency_key=idempotency_key)

    async def start_interpretation(self, project_id, protocol_id, run_ids: list,
                                   hypothesis_ids: list | None = None,
                                   branch_id=None, idempotency_key=None) -> dict:
        return await self.start_workflow(
            WorkflowType.RESULT_INTERPRETATION.value, project_id,
            {"task_prefix": f"interp_{uuid.uuid4().hex[:6]}",
             "protocol_id": str(protocol_id),
             "run_ids": [str(r) for r in run_ids],
             "hypothesis_ids": [str(h) for h in (hypothesis_ids or [])],
             "run_group_id": f"group_{uuid.uuid4().hex[:8]}"},
            branch_id=branch_id, idempotency_key=idempotency_key)

    async def start_decision_review(self, project_id, question: str = "",
                                    branch_id=None, idempotency_key=None) -> dict:
        return await self.start_workflow(
            WorkflowType.DECISION_REVIEW.value, project_id,
            {"task_prefix": f"decrev_{uuid.uuid4().hex[:6]}",
             "observed_problem": question},
            branch_id=branch_id, idempotency_key=idempotency_key)

    async def _wf(self, workflow_id) -> models.WorkflowInstance:
        wf = await self.session.get(models.WorkflowInstance,
                                    uuid.UUID(str(workflow_id)))
        if wf is None:
            raise NotFoundError("工作流不存在")
        await self._project(wf.project_id)
        return wf

    async def get_workflow(self, workflow_id) -> dict:
        self.auth.require_read()
        wf = await self._wf(workflow_id)
        return {**self._wf_ref(wf),
                "workflow_type": wf.workflow_type,
                "waiting_approval_id": (wf.checkpoint or {}).get(
                    "waiting_approval_id"),
                "created_at": wf.created_at.isoformat()}

    async def cancel_workflow(self, workflow_id) -> dict:
        self.auth.require_write()
        await self._wf(workflow_id)
        wf = await cancel_instance(self.session, uuid.UUID(str(workflow_id)),
                                   actor_id=str(self.auth.user.id))
        await self._audit("workflow_cancelled", "workflow", str(workflow_id))
        return self._wf_ref(wf)

    async def resume_workflow(self, workflow_id) -> dict:
        self.auth.require_write()
        await self._wf(workflow_id)
        wf = await resume_instance(self.session, uuid.UUID(str(workflow_id)),
                                   self.workflow_services(),
                                   actor_id=str(self.auth.user.id))
        await self._audit("workflow_resumed", "workflow", str(workflow_id))
        return self._wf_ref(wf)

    async def workflow_events(self, workflow_id, after_sequence: int = 0,
                              limit: int = 500) -> list[dict]:
        self.auth.require_read()
        wf = await self._wf(workflow_id)
        events = await list_events(self.session, wf.id, after_sequence, limit)
        return [{"event_id": str(e.id), "sequence": e.sequence_no,
                 "timestamp": e.created_at.isoformat(), "type": e.event_type,
                 "actor": e.actor_id, "payload": e.payload} for e in events]

    async def workflow_audit(self, workflow_id) -> dict:
        self.auth.require_read()
        wf = await self._wf(workflow_id)
        rows = (await self.session.execute(
            select(models.AgentInvocation, models.AgentOutput)
            .join(models.AgentOutput,
                  models.AgentOutput.invocation_id == models.AgentInvocation.id)
            .where(models.AgentInvocation.workflow_id == wf.id)
            .order_by(models.AgentInvocation.created_at))).all()
        audits = [{"phase": inv.phase, "role": inv.agent_type, "audit": out.payload,
                   "context_visibility": inv.context_visibility,
                   "model": f"{inv.model_provider}/{inv.model_name}"}
                  for inv, out in rows if out.schema_name == "PremiseAudit"]
        others = [{"phase": inv.phase, "role": inv.agent_type,
                   "schema": out.schema_name, "payload": out.payload}
                  for inv, out in rows if out.schema_name != "PremiseAudit"]
        return {"audits": audits, "outputs": others}

    # ----------------------------------------------------------- experiments
    async def create_protocol(self, project_id, body: dict, *,
                              protocol_key: str | None = None,
                              hypothesis_ids: list | None = None,
                              branch_id=None,
                              research_contract_version: int | None = None) -> dict:
        self.auth.require_write()
        project = await self._project(project_id)
        parsed = ProtocolBody.model_validate(body)
        if parsed.experiment_mode == "confirmatory" and not parsed.primary_metric_ids():
            raise ValidationFailedError("验证性实验必须预注册主指标",
                                        suggested_action="add_primary_metrics")
        key = protocol_key or f"exp_{uuid.uuid4().hex[:8]}"
        existing = (await self.session.execute(
            select(models.ExperimentProtocol)
            .where(models.ExperimentProtocol.protocol_key == key)
            .order_by(models.ExperimentProtocol.version.desc()))).scalars().first()
        protocol = models.ExperimentProtocol(
            protocol_key=key, project_id=project.id,
            branch_id=uuid.UUID(str(branch_id)) if branch_id else None,
            version=(existing.version + 1) if existing else 1,
            research_contract_version=research_contract_version,
            hypothesis_ids=[str(h) for h in (hypothesis_ids or [])],
            research_purpose=parsed.research_purpose,
            experiment_mode=parsed.experiment_mode,
            body=parsed.model_dump(mode="json"),
            status=ProtocolStatus.DRAFT.value,
            supersedes_id=existing.id if existing else None,
            created_by=self.auth.user.id)
        self.session.add(protocol)
        await self.session.flush()
        await self._audit("protocol_drafted", "protocol", str(protocol.id),
                          new={"version": protocol.version, "key": key,
                               "project_id": str(project.id)})
        return self._protocol_out(protocol)

    @staticmethod
    def _protocol_out(p: models.ExperimentProtocol) -> dict:
        return {"id": str(p.id), "protocol_key": p.protocol_key,
                "version": p.version, "project_id": str(p.project_id),
                "status": p.status, "experiment_mode": p.experiment_mode,
                "research_purpose": p.research_purpose,
                "hypothesis_ids": p.hypothesis_ids, "body": p.body}

    async def list_protocols(self, project_id) -> list[dict]:
        self.auth.require_read()
        project = await self._project(project_id)
        rows = (await self.session.execute(
            select(models.ExperimentProtocol)
            .where(models.ExperimentProtocol.project_id == project.id)
            .order_by(models.ExperimentProtocol.created_at.desc()))).scalars().all()
        return [self._protocol_out(p) for p in rows]

    async def get_protocol(self, protocol_id) -> dict:
        self.auth.require_read()
        p = await self.session.get(models.ExperimentProtocol,
                                   uuid.UUID(str(protocol_id)))
        if p is None:
            raise NotFoundError("协议不存在")
        await self._project(p.project_id)
        return self._protocol_out(p)

    async def submit_protocol_approval(self, protocol_id) -> dict:
        self.auth.require_write()
        p = await self.session.get(models.ExperimentProtocol,
                                   uuid.UUID(str(protocol_id)))
        if p is None:
            raise NotFoundError("协议不存在")
        await self._project(p.project_id)
        if p.status != ProtocolStatus.DRAFT.value:
            raise ResourceConflictError(f"状态 {p.status} 不能提交审批")
        if not p.body.get("metrics", {}).get("primary"):
            raise ValidationFailedError("协议缺少主指标，不能提交审批")
        p.status = ProtocolStatus.PENDING_APPROVAL.value
        approval = models.ApprovalRequest(
            workspace_id=self.auth.workspace.id, project_id=p.project_id,
            action_type="protocol_approval", risk_level="R2",
            requested_by=str(self.auth.user.id),
            reason=f"实验协议 {p.protocol_key} v{p.version} 待批准",
            context={"protocol_id": str(p.id), "version": p.version,
                     "project_id": str(p.project_id),
                     "primary_metrics": [m.get("id") for m in
                                         p.body.get("metrics", {}).get("primary", [])]},
            cost_estimate=p.body.get("resource_limits", {}))
        self.session.add(approval)
        await self.session.flush()
        await self._audit("protocol_submitted", "protocol", str(p.id),
                          new={"project_id": str(p.project_id)})
        return {"approval_id": str(approval.id), "protocol_status": p.status}

    async def approve_protocol(self, protocol_id) -> dict:
        """Approval freezes the version (§10.1)."""
        self.auth.require_approver()
        p = await self.session.get(models.ExperimentProtocol,
                                   uuid.UUID(str(protocol_id)))
        if p is None:
            raise NotFoundError("协议不存在")
        await self._project(p.project_id)
        if p.status not in (ProtocolStatus.PENDING_APPROVAL.value,
                            ProtocolStatus.DRAFT.value):
            raise ResourceConflictError(f"状态 {p.status} 不能批准")
        p.status = ProtocolStatus.APPROVED.value
        p.approved_by = self.auth.user.id
        p.approved_at = datetime.now(UTC)
        await self._audit("protocol_approved", "protocol", str(p.id),
                          new={"version": p.version,
                               "project_id": str(p.project_id)})
        await self.session.flush()
        return self._protocol_out(p)

    async def protocol_change_request(self, protocol_id, reason: str = "",
                                      changes: dict | None = None) -> dict:
        self.auth.require_write()
        p = await self.session.get(models.ExperimentProtocol,
                                   uuid.UUID(str(protocol_id)))
        if p is None:
            raise NotFoundError("协议不存在")
        await self._project(p.project_id)
        approval = models.ApprovalRequest(
            workspace_id=self.auth.workspace.id, project_id=p.project_id,
            action_type="protocol_modify", risk_level="R3",
            requested_by=str(self.auth.user.id),
            reason=reason or "协议变更请求",
            context={"protocol_id": str(p.id), "proposed_changes": changes or {},
                     "project_id": str(p.project_id)})
        self.session.add(approval)
        await self.session.flush()
        return {"approval_id": str(approval.id), "status": "pending"}

    async def _run(self, run_id) -> models.ExperimentRun:
        run = await self.session.get(models.ExperimentRun, uuid.UUID(str(run_id)))
        if run is None:
            raise NotFoundError("运行不存在")
        await self._project(run.project_id)
        return run

    async def list_runs(self, project_id, protocol_id=None,
                        limit: int = 50) -> list[dict]:
        self.auth.require_read()
        project = await self._project(project_id)
        stmt = select(models.ExperimentRun).where(
            models.ExperimentRun.project_id == project.id)
        if protocol_id:
            stmt = stmt.where(models.ExperimentRun.protocol_id ==
                              uuid.UUID(str(protocol_id)))
        stmt = stmt.order_by(models.ExperimentRun.created_at.desc()).limit(min(limit, 200))
        rows = (await self.session.execute(stmt)).scalars().all()
        return [{"id": str(r.id), "protocol_id": str(r.protocol_id),
                 "protocol_version": r.protocol_version, "state": r.state,
                 "backend": r.backend, "seed": r.seed, "exit_code": r.exit_code}
                for r in rows]

    async def get_run(self, run_id) -> dict:
        self.auth.require_read()
        r = await self._run(run_id)
        return {"id": str(r.id), "protocol_id": str(r.protocol_id),
                "protocol_version": r.protocol_version, "state": r.state,
                "backend": r.backend, "command": r.command, "seed": r.seed,
                "code_ref": r.code_ref, "data_ref": r.data_ref,
                "external_job_id": r.external_job_id, "exit_code": r.exit_code,
                "idempotency_key": r.idempotency_key}

    async def run_metrics(self, run_id) -> list[dict]:
        self.auth.require_read()
        r = await self._run(run_id)
        rows = (await self.session.execute(
            select(models.RunMetric).where(models.RunMetric.run_id == r.id)
            .order_by(models.RunMetric.metric_name, models.RunMetric.step))
        ).scalars().all()
        series: dict[str, list] = {}
        for m in rows:
            series.setdefault(m.metric_name, []).append(
                {"value": m.value, "step": m.step, "split": m.split,
                 "is_primary": m.is_primary})
        return [{"metric_name": k, "points": v} for k, v in series.items()]

    async def run_artifacts(self, run_id) -> list[dict]:
        self.auth.require_read()
        r = await self._run(run_id)
        rows = (await self.session.execute(
            select(models.RunArtifact)
            .where(models.RunArtifact.run_id == r.id))).scalars().all()
        return [{"id": str(a.id), "type": a.artifact_type, "uri": a.uri,
                 "content_hash": a.content_hash, "size_bytes": a.size_bytes,
                 "metadata": a.metadata_} for a in rows]

    async def run_logs(self, run_id, stream: str = "stdout") -> dict:
        self.auth.require_read()
        r = await self._run(run_id)
        from pathlib import Path

        from experiments.execution_adapters import get_adapter

        adapter = get_adapter(r.backend)
        log_path = Path(adapter.root) / str(r.id) / f"{stream}.log" \
            if r.backend == "local" else None
        if log_path is None or not log_path.exists():
            return {"lines": [], "note": "日志不可用（远程后端或尚未产生）"}
        return {"lines": log_path.read_text(
            encoding="utf-8", errors="replace").splitlines()[-500:]}

    async def cancel_run(self, run_id) -> dict:
        self.auth.require_write()
        r = await self._run(run_id)
        if r.state in (RunState.SUCCEEDED.value, RunState.FAILED.value,
                       RunState.CANCELLED.value, RunState.TIMED_OUT.value):
            return {"id": str(r.id), "state": r.state}
        r = await self.run_service.cancel(r)
        await self._audit("run_cancelled", "run", str(r.id))
        return {"id": str(r.id), "state": r.state}

    async def refresh_run(self, run_id) -> dict:
        self.auth.require_read()
        r = await self._run(run_id)
        r = await self.run_service.refresh_status(r)
        return {"id": str(r.id), "state": r.state, "exit_code": r.exit_code}

    async def integrity_check(self, run_id) -> dict:
        self.auth.require_write()
        r = await self._run(run_id)
        protocol = await self.session.get(models.ExperimentProtocol, r.protocol_id)
        siblings = (await self.session.execute(
            select(models.ExperimentRun).where(
                models.ExperimentRun.protocol_id == r.protocol_id,
                models.ExperimentRun.protocol_version == r.protocol_version))
        ).scalars().all()
        facts = []
        for sib in siblings:
            metrics = (await self.session.execute(
                select(models.RunMetric)
                .where(models.RunMetric.run_id == sib.id))).scalars().all()
            facts.append(RunFacts(
                run_id=str(sib.id), state=sib.state, seed=sib.seed,
                protocol_version=sib.protocol_version,
                metrics=[{"metric_name": x.metric_name, "value": x.value,
                          "step": x.step, "split": x.split,
                          "is_primary": x.is_primary} for x in metrics],
                config=sib.environment.get("config", {}),
                metric_impl_hashes=sib.environment.get("metric_impl_hashes")))
        report = run_integrity_checks(
            {"id": str(protocol.id), "version": protocol.version,
             "body": protocol.body}, facts)
        row = models.IntegrityReport(
            project_id=r.project_id, run_ids=[str(s.id) for s in siblings],
            protocol_id=protocol.id, verdict=report.verdict,
            checks=[c.model_dump() for c in report.checks])
        self.session.add(row)
        await self.session.flush()
        await self._audit("integrity_checked", "integrity_report", str(row.id),
                          new={"verdict": report.verdict,
                               "project_id": str(r.project_id)})
        return {"id": str(row.id), "verdict": report.verdict,
                "checks": [c.model_dump() for c in report.checks]}

    async def list_integrity_reports(self, project_id) -> list[dict]:
        self.auth.require_read()
        project = await self._project(project_id)
        rows = (await self.session.execute(
            select(models.IntegrityReport)
            .where(models.IntegrityReport.project_id == project.id)
            .order_by(models.IntegrityReport.created_at.desc()))).scalars().all()
        return [{"id": str(r.id), "run_ids": r.run_ids, "verdict": r.verdict,
                 "checks": r.checks,
                 "protocol_id": str(r.protocol_id) if r.protocol_id else None}
                for r in rows]

    async def list_interpretations(self, project_id) -> list[dict]:
        self.auth.require_read()
        project = await self._project(project_id)
        rows = (await self.session.execute(
            select(models.ExperimentInterpretation)
            .where(models.ExperimentInterpretation.project_id == project.id)
            .order_by(models.ExperimentInterpretation.created_at.desc()))
        ).scalars().all()
        return [{"id": str(i.id), "run_group_id": i.run_group_id,
                 "run_ids": i.run_ids, "hypothesis_ids": i.hypothesis_ids,
                 "protocol_ref": i.protocol_ref,
                 "observed_results": i.observed_results,
                 "supported_conclusions": i.supported_conclusions,
                 "unsupported_conclusions": i.unsupported_conclusions,
                 "epistemic_update_proposal": i.epistemic_update_proposal,
                 "review_status": i.review_status} for i in rows]

    async def review_interpretation(self, interpretation_id, action: str,
                                    note: str = "") -> dict:
        self.auth.require_approver()
        interp = await self.session.get(models.ExperimentInterpretation,
                                        uuid.UUID(str(interpretation_id)))
        if interp is None:
            raise NotFoundError("解释记录不存在")
        await self._project(interp.project_id)
        old = interp.review_status
        interp.review_status = "human_verified" if action == "approve" else "rejected"
        await self._audit("interpretation_reviewed", "interpretation",
                          str(interp.id), old={"review_status": old},
                          new={"review_status": interp.review_status,
                               "note": note,
                               "project_id": str(interp.project_id)})
        return {"id": str(interp.id), "review_status": interp.review_status}

    async def list_failures(self, project_id, q: str | None = None) -> list[dict]:
        self.auth.require_read()
        project = await self._project(project_id)
        if q:
            return await find_prior_failures(self.session, project_id=project.id,
                                             idea_text=q, conditions={})
        rows = (await self.session.execute(
            select(models.FailureCase)
            .where(models.FailureCase.project_id == project.id))).scalars().all()
        return [{"failure_case_id": str(f.id),
                 "observed_behavior": f.observed_behavior,
                 "conditions": f.conditions, "status": f.status,
                 "retry_if": f.retry_if, "review_status": f.review_status}
                for f in rows]

    async def list_decisions(self, project_id) -> list[dict]:
        self.auth.require_read()
        project = await self._project(project_id)
        rows = (await self.session.execute(
            select(models.Decision)
            .where(models.Decision.project_id == project.id)
            .order_by(models.Decision.created_at.desc()))).scalars().all()
        return [{"id": str(d.id), "subject": d.subject, "choice": d.choice,
                 "options": d.options, "rationale": d.rationale,
                 "evidence_refs": d.evidence_refs, "status": d.status,
                 "conditions_to_revisit": d.conditions_to_revisit,
                 "created_at": d.created_at.isoformat()} for d in rows]

    async def create_decision(self, project_id, *, subject: str, choice: str,
                              options: list | None = None, rationale: str = "",
                              evidence_refs: list | None = None,
                              conditions_to_revisit: list | None = None,
                              branch_id=None, supersedes_id=None) -> dict:
        self.auth.require_write()
        project = await self._project(project_id)
        if supersedes_id:
            prior = await self.session.get(models.Decision,
                                           uuid.UUID(str(supersedes_id)))
            if prior is not None:
                prior.status = "superseded"
        decision = models.Decision(
            project_id=project.id,
            branch_id=uuid.UUID(str(branch_id)) if branch_id else None,
            subject=subject, options=options or [], choice=choice,
            rationale=rationale, evidence_refs=evidence_refs or [],
            conditions_to_revisit=conditions_to_revisit or [],
            actor_id=self.auth.user.id,
            supersedes_id=uuid.UUID(str(supersedes_id)) if supersedes_id else None)
        self.session.add(decision)
        await self.session.flush()
        await self._audit("decision_recorded", "decision", str(decision.id),
                          new={"project_id": str(project.id), "subject": subject,
                               "choice": choice})
        return {"id": str(decision.id)}

    # ---------------------------------------------------- approvals/timeline
    async def list_approvals(self, status: str | None = "pending",
                             project_id=None, limit: int = 50) -> list[dict]:
        self.auth.require_read()
        stmt = select(models.ApprovalRequest).where(
            models.ApprovalRequest.workspace_id == self.auth.workspace.id)
        if status:
            stmt = stmt.where(models.ApprovalRequest.decision == status)
        if project_id:
            stmt = stmt.where(models.ApprovalRequest.project_id ==
                              uuid.UUID(str(project_id)))
        stmt = stmt.order_by(models.ApprovalRequest.created_at.desc()).limit(min(limit, 200))
        rows = (await self.session.execute(stmt)).scalars().all()
        now = datetime.now(UTC)
        out = []
        for a in rows:
            expired = a.expires_at is not None and a.expires_at < now
            out.append({"id": str(a.id), "action_type": a.action_type,
                        "risk_level": a.risk_level,
                        "decision": "expired" if expired and a.decision == "pending"
                        else a.decision,
                        "reason": a.reason, "context": a.context,
                        "cost_estimate": a.cost_estimate,
                        "created_at": a.created_at.isoformat(),
                        "workflow_id": str(a.workflow_id) if a.workflow_id else None})
        return out

    async def decide_approval(self, approval_id, decision: str, note: str = "",
                              user_confirmation: str = "") -> dict:
        """Server-side gate: expiry, R4 default-deny; workflow-bound approvals
        resume/block the workflow. `user_confirmation` records what the human
        actually said (plugin mode: relayed by the host agent)."""
        self.auth.require_approver()
        approval = await self.session.get(models.ApprovalRequest,
                                          uuid.UUID(str(approval_id)))
        if approval is None or approval.workspace_id != self.auth.workspace.id:
            raise NotFoundError("审批请求不存在")
        if approval.decision != ApprovalStatus.PENDING.value:
            raise ResourceConflictError(f"审批已处理: {approval.decision}")
        if approval.expires_at is not None and \
                approval.expires_at < datetime.now(UTC):
            approval.decision = ApprovalStatus.EXPIRED.value
            await self.session.flush()
            raise ResourceConflictError("审批已过期，不能继续授权新执行（§8.3）")
        if approval.risk_level == "R4":
            raise ResourceConflictError(
                "R4 操作默认拒绝；需要独立管理权限与二次确认",
                details={"action_type": approval.action_type})
        approval.decision = (ApprovalStatus.APPROVED.value if decision == "approve"
                             else ApprovalStatus.REJECTED.value)
        approval.decided_by = self.auth.user.id
        approval.decided_at = datetime.now(UTC)
        approval.decision_note = note or user_confirmation
        await self.session.flush()
        await self._audit("approval_decided", "approval", str(approval.id),
                          new={"decision": approval.decision,
                               "note": approval.decision_note,
                               "user_confirmation": user_confirmation[:200]})
        if approval.action_type == "protocol_approval" and decision == "approve":
            pid = approval.context.get("protocol_id")
            if pid:
                p = await self.session.get(models.ExperimentProtocol, uuid.UUID(pid))
                if p is not None:
                    p.status = ProtocolStatus.APPROVED.value
                    p.approved_by = self.auth.user.id
                    p.approved_at = datetime.now(UTC)
        if approval.action_type == "contract_approval" and decision == "approve":
            cid = approval.context.get("contract_id")
            if cid:
                c = await self.session.get(models.ResearchContract, uuid.UUID(cid))
                if c is not None and c.approval_status in ("pending_review", "draft"):
                    c.approval_status = ContractStatus.APPROVED.value
                    c.approved_by = self.auth.user.id
                    c.approved_at = datetime.now(UTC)
        wf_snap = None
        if approval.workflow_id:
            wf = await resume_instance(self.session, approval.workflow_id,
                                       self.workflow_services(),
                                       actor_id=str(self.auth.user.id))
            wf_snap = {"workflow_id": str(wf.id), "state": wf.status}
        return {"id": str(approval.id), "decision": approval.decision,
                "workflow": wf_snap}

    async def timeline(self, project_id, branch_id=None,
                       event_types: str | None = None, limit: int = 100) -> list[dict]:
        """Workflow events + audited domain actions for the project (§12.2)."""
        self.auth.require_read()
        project = await self._project(project_id)
        stmt = (select(models.WorkflowEvent, models.WorkflowInstance)
                .join(models.WorkflowInstance,
                      models.WorkflowInstance.id == models.WorkflowEvent.workflow_id)
                .where(models.WorkflowInstance.project_id == project.id))
        if branch_id:
            stmt = stmt.where(models.WorkflowInstance.branch_id ==
                              uuid.UUID(str(branch_id)))
        if event_types:
            stmt = stmt.where(models.WorkflowEvent.event_type.in_(
                event_types.split(",")))
        stmt = stmt.order_by(models.WorkflowEvent.created_at.desc()).limit(limit)
        rows = (await self.session.execute(stmt)).all()
        events = [{"event_id": str(e.id), "workflow_id": str(e.workflow_id),
                   "workflow_type": wf.workflow_type, "sequence": e.sequence_no,
                   "type": e.event_type, "actor": e.actor_id, "payload": e.payload,
                   "timestamp": e.created_at.isoformat()} for e, wf in rows]
        audit_rows = (await self.session.execute(
            select(models.AuditLog)
            .where(models.AuditLog.workspace_id == self.auth.workspace.id)
            .order_by(models.AuditLog.created_at.desc()).limit(limit))
        ).scalars().all()
        pid_str = str(project.id)
        for a in audit_rows:
            refs = {**a.old_refs, **a.new_refs}
            if a.action.startswith("mcp_tool:"):
                continue
            if pid_str not in str(refs) and pid_str not in a.resource_id:
                if not (a.action == "project_created" and a.resource_id == pid_str):
                    continue
            events.append({"event_id": str(a.id), "workflow_id": None,
                           "workflow_type": "domain", "sequence": 0,
                           "type": a.action, "actor": a.actor_id,
                           "payload": {"resource_kind": a.resource_kind,
                                       "resource_id": a.resource_id,
                                       **({"refs": refs} if refs else {})},
                           "timestamp": a.created_at.isoformat()})
        events.sort(key=lambda e: e["timestamp"], reverse=True)
        return events[:limit]

    # ------------------------------------------------------------------ jobs
    async def get_job(self, job_id) -> dict:
        self.auth.require_read()
        job = await self.session.get(models.IngestionJob, uuid.UUID(str(job_id)))
        if job is None or job.workspace_id != self.auth.workspace.id:
            raise NotFoundError("任务不存在")
        return {"job_id": str(job.id), "source": job.source,
                "stage": job.pipeline_stage, "status": job.stage_status,
                "progress": job.progress, "error": job.error,
                "retry_count": job.retry_count, "stage_history": job.stage_history,
                "document_id": str(job.document_id) if job.document_id else None,
                "paper_id": str(job.paper_id) if job.paper_id else None}

    async def list_jobs(self, limit: int = 50) -> list[dict]:
        self.auth.require_read()
        rows = (await self.session.execute(
            select(models.IngestionJob)
            .where(models.IngestionJob.workspace_id == self.auth.workspace.id)
            .order_by(models.IngestionJob.created_at.desc())
            .limit(min(limit, 200)))).scalars().all()
        return [{"job_id": str(j.id), "source": j.source,
                 "stage": j.pipeline_stage, "status": j.stage_status,
                 "progress": j.progress,
                 "created_at": j.created_at.isoformat()} for j in rows]

    async def retry_job(self, job_id) -> dict:
        self.auth.require_write()
        job = await self.session.get(models.IngestionJob, uuid.UUID(str(job_id)))
        if job is None or job.workspace_id != self.auth.workspace.id:
            raise NotFoundError("任务不存在")
        pipeline = IngestionPipeline(
            self.session, object_store=self.store,
            vector_index=self.vector_index, agent_runner=self.agent_runner)
        job = await pipeline.resume(job.id)
        return {"job_id": str(job.id), "status": job.stage_status,
                "stage": job.pipeline_stage}

    async def audit_logs(self, limit: int = 100) -> list[dict]:
        self.auth.require_approver()
        rows = (await self.session.execute(
            select(models.AuditLog)
            .where(models.AuditLog.workspace_id == self.auth.workspace.id)
            .order_by(models.AuditLog.created_at.desc())
            .limit(min(limit, 500)))).scalars().all()
        return [{"id": str(a.id), "actor": a.actor_id, "action": a.action,
                 "resource_kind": a.resource_kind, "resource_id": a.resource_id,
                 "old_refs": a.old_refs, "new_refs": a.new_refs,
                 "timestamp": a.created_at.isoformat()} for a in rows]

    # ------------------------------------------------------- failure memory
    async def find_prior_failures(self, project_id, idea: str,
                                  conditions: dict | None = None) -> list[dict]:
        self.auth.require_read()
        project = await self._project(project_id)
        return await find_prior_failures(self.session, project_id=project.id,
                                         idea_text=idea, conditions=conditions or {})


def hash_file(path) -> str:
    from pathlib import Path

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
