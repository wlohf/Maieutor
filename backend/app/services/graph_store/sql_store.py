"""Strictly user-scoped SQL implementation of the fixed graph paths."""
from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from typing import Any

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.concept import Concept, ConceptEdge, ConceptLink
from app.models.knowledge import (
    Claim,
    ClaimConceptLink,
    ClaimEvidence,
    ClaimRelation,
    KnowledgeSource,
    KnowledgeSourceRevision,
)
from app.services.graph_store.base import (
    CLAIM_PATTERNS,
    CONCEPT_PATTERNS,
    GraphEdgeRef,
    GraphHit,
    GraphNodeRef,
    GraphPath,
    TraversalDirection,
)

_UNDIRECTED_CONCEPT_RELATIONS = frozenset({"related_to", "contradicts", "analogous_to"})
_ALLOWED_CONCEPT_PATH_RELATIONS = frozenset(
    {"prerequisite_of", "related_to", "part_of", "example_of", "contradicts", "analogous_to"}
)


def _ids(values: Sequence[int]) -> tuple[int, ...]:
    return tuple(dict.fromkeys(int(value) for value in values if int(value) > 0))


def _bounds(depth: int, limit: int) -> tuple[int, int]:
    return max(1, min(3, int(depth))), max(1, min(100, int(limit)))


def _validate(patterns: Sequence[str], allowed: frozenset[str]) -> tuple[str, ...]:
    selected = tuple(dict.fromkeys(str(value) for value in patterns))
    unknown = set(selected) - allowed
    if unknown:
        raise ValueError(f"unsupported graph pattern: {', '.join(sorted(unknown))}")
    return selected


def _visible_claim(claim: Any, revision: Any, source: Any, *, user_id: int):
    return and_(
        claim.user_id == user_id,
        claim.review_status == "confirmed",
        claim.lifecycle_status == "active",
        revision.id == claim.source_revision_id,
        revision.user_id == user_id,
        revision.status == "current",
        source.id == revision.knowledge_source_id,
        source.user_id == user_id,
        source.status == "active",
        exists().where(
            ClaimEvidence.claim_id == claim.id,
            ClaimEvidence.user_id == user_id,
        ),
    )


class SqlGraphStore:
    """Query only the product-safe graph; SQL remains authoritative."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def _eligible_claim_ids(self, user_id: int, claim_ids: Sequence[int]) -> set[int]:
        ids = _ids(claim_ids)
        if not ids:
            return set()
        rows = await self.db.scalars(
            select(Claim.id)
            .join(KnowledgeSourceRevision, KnowledgeSourceRevision.id == Claim.source_revision_id)
            .join(KnowledgeSource, KnowledgeSource.id == KnowledgeSourceRevision.knowledge_source_id)
            .where(Claim.id.in_(ids), _visible_claim(Claim, KnowledgeSourceRevision, KnowledgeSource, user_id=user_id))
        )
        return {int(value) for value in rows.all()}

    async def expand_claims(self, *, user_id: int, claim_ids: Sequence[int], patterns: Sequence[str], depth: int = 1, limit: int = 50) -> list[GraphHit]:
        max_depth, max_hits = _bounds(depth, limit)
        selected = _validate(patterns, CLAIM_PATTERNS)
        starts = await self._eligible_claim_ids(int(user_id), claim_ids)
        if not starts:
            return []
        hits: dict[int, GraphHit] = {}

        if "shared_concept_claims" in selected:
            anchor_link = aliased(ClaimConceptLink)
            target_link = aliased(ClaimConceptLink)
            rows = await self.db.execute(
                select(target_link.claim_id, target_link.concept_id, target_link.confidence, Claim.confidence)
                .join(anchor_link, anchor_link.concept_id == target_link.concept_id)
                .join(Claim, Claim.id == target_link.claim_id)
                .join(KnowledgeSourceRevision, KnowledgeSourceRevision.id == Claim.source_revision_id)
                .join(KnowledgeSource, KnowledgeSource.id == KnowledgeSourceRevision.knowledge_source_id)
                .where(
                    anchor_link.user_id == int(user_id),
                    anchor_link.claim_id.in_(starts),
                    anchor_link.review_status == "confirmed",
                    target_link.user_id == int(user_id),
                    target_link.review_status == "confirmed",
                    target_link.claim_id.not_in(starts),
                    _visible_claim(Claim, KnowledgeSourceRevision, KnowledgeSource, user_id=int(user_id)),
                )
                .order_by(target_link.confidence.desc(), target_link.claim_id.asc())
                .limit(max_hits)
            )
            for claim_id, concept_id, link_confidence, claim_confidence in rows.all():
                confidence = min(float(link_confidence), float(claim_confidence))
                hit = GraphHit("claim", int(claim_id), "shared_concept_claims", 1, confidence, ({"type": "concept", "id": int(concept_id)},), {"concept_id": int(concept_id)})
                previous = hits.get(int(claim_id))
                if previous is None or hit.confidence > previous.confidence:
                    hits[int(claim_id)] = hit

        if "direct_claim_relations" in selected:
            frontier = set(starts)
            visited = set(starts)
            for hop in range(1, max_depth + 1):
                if not frontier or len(hits) >= max_hits:
                    break
                relations = list((await self.db.scalars(
                    select(ClaimRelation).where(
                        ClaimRelation.user_id == int(user_id),
                        ClaimRelation.review_status == "confirmed",
                        or_(ClaimRelation.from_claim_id.in_(frontier), ClaimRelation.to_claim_id.in_(frontier)),
                    ).order_by(ClaimRelation.confidence.desc(), ClaimRelation.id.asc())
                )).all())
                candidates = {
                    int(row.to_claim_id if int(row.from_claim_id) in frontier else row.from_claim_id)
                    for row in relations
                } - visited
                eligible = await self._eligible_claim_ids(int(user_id), tuple(candidates))
                next_frontier: set[int] = set()
                for row in relations:
                    candidate = int(row.to_claim_id if int(row.from_claim_id) in frontier else row.from_claim_id)
                    if candidate not in eligible or candidate in visited:
                        continue
                    next_frontier.add(candidate)
                    hits[candidate] = GraphHit(
                        "claim", candidate, "direct_claim_relations", hop, float(row.confidence),
                        ({"type": "claim_relation", "id": int(row.id), "relation_type": str(row.relation_type)},),
                        {"relation_id": int(row.id), "relation_type": str(row.relation_type), "rationale": str(row.rationale or "")},
                    )
                visited.update(next_frontier)
                frontier = next_frontier

        return sorted(hits.values(), key=lambda row: (-row.confidence, row.depth, row.object_id))[:max_hits]

    async def expand_concepts(self, *, user_id: int, concept_ids: Sequence[int], patterns: Sequence[str], depth: int = 1, limit: int = 50) -> list[GraphHit]:
        max_depth, max_hits = _bounds(depth, limit)
        selected = _validate(patterns, CONCEPT_PATTERNS)
        owned = set((await self.db.scalars(select(Concept.id).where(Concept.user_id == int(user_id), Concept.review_status == "confirmed", Concept.id.in_(_ids(concept_ids) or (-1,))))).all())
        if not owned:
            return []
        hits: dict[tuple[str, int], GraphHit] = {}
        if "concept_structure" in selected:
            frontier = {int(value) for value in owned}
            visited = set(frontier)
            for hop in range(1, max_depth + 1):
                edges = list((await self.db.scalars(select(ConceptEdge).where(
                    ConceptEdge.user_id == int(user_id), ConceptEdge.review_status == "confirmed",
                    ConceptEdge.edge_type.in_(("prerequisite_of", "related_to")),
                    or_(ConceptEdge.from_concept_id.in_(frontier), ConceptEdge.to_concept_id.in_(frontier)),
                ).order_by(ConceptEdge.confidence.desc(), ConceptEdge.id.asc()))).all())
                candidates = {int(e.to_concept_id if int(e.from_concept_id) in frontier else e.from_concept_id) for e in edges} - visited
                allowed = set((await self.db.scalars(select(Concept.id).where(Concept.user_id == int(user_id), Concept.review_status == "confirmed", Concept.id.in_(candidates or (-1,))))).all())
                for edge in edges:
                    candidate = int(edge.to_concept_id if int(edge.from_concept_id) in frontier else edge.from_concept_id)
                    if candidate in allowed:
                        hits[("concept", candidate)] = GraphHit("concept", candidate, "concept_structure", hop, float(edge.confidence), ({"type": "concept_edge", "id": int(edge.id), "edge_type": str(edge.edge_type)},))
                visited.update(int(value) for value in allowed)
                frontier = {int(value) for value in allowed}
                if not frontier:
                    break
        if "personal_evidence_by_concept" in selected:
            links = list((await self.db.scalars(select(ConceptLink).where(ConceptLink.user_id == int(user_id), ConceptLink.concept_id.in_(owned), ConceptLink.target_type.in_(("note", "wrong_question"))).order_by(ConceptLink.id.asc()).limit(max_hits))).all())
            for link in links:
                key = (str(link.target_type), int(link.target_id))
                hits[key] = GraphHit(str(link.target_type), int(link.target_id), "personal_evidence_by_concept", 1, 1.0, ({"type": "concept", "id": int(link.concept_id)},), {"concept_id": int(link.concept_id)})
        return sorted(hits.values(), key=lambda row: (-row.confidence, row.depth, row.object_type, row.object_id))[:max_hits]

    async def source_claims(self, *, user_id: int, source_id: int, limit: int = 50) -> list[GraphHit]:
        _, max_hits = _bounds(1, limit)
        rows = await self.db.scalars(
            select(Claim)
            .join(KnowledgeSourceRevision, KnowledgeSourceRevision.id == Claim.source_revision_id)
            .join(KnowledgeSource, KnowledgeSource.id == KnowledgeSourceRevision.knowledge_source_id)
            .where(KnowledgeSource.id == int(source_id), _visible_claim(Claim, KnowledgeSourceRevision, KnowledgeSource, user_id=int(user_id)))
            .order_by(Claim.id.asc()).limit(max_hits)
        )
        return [GraphHit("claim", int(row.id), "source_claims", 1, float(row.confidence), ({"type": "source", "id": int(source_id)},)) for row in rows.all()]

    async def find_concept_paths(
        self,
        *,
        user_id: int,
        start_concept_ids: Sequence[int],
        target_concept_ids: Sequence[int],
        relation_types: Sequence[str],
        direction: TraversalDirection = "outgoing",
        max_depth: int = 4,
        limit: int = 10,
    ) -> list[GraphPath]:
        """Bounded, user-scoped BFS shortest-path search over canonical SQL concept edges."""
        uid = int(user_id)
        starts = _ids(start_concept_ids)
        targets = set(_ids(target_concept_ids))
        if not starts or not targets:
            return []

        bounded_depth = max(1, min(6, int(max_depth)))
        bounded_limit = max(1, min(20, int(limit)))
        selected_relations = tuple(
            dict.fromkeys(str(value).strip() for value in relation_types if str(value).strip())
        )
        unknown = set(selected_relations) - _ALLOWED_CONCEPT_PATH_RELATIONS
        if not selected_relations or unknown:
            raise ValueError(f"unsupported concept path relation: {', '.join(sorted(unknown))}")
        if direction not in ("outgoing", "incoming", "both"):
            raise ValueError(f"unsupported traversal direction: {direction}")

        confirmed_concepts = set(
            (
                await self.db.scalars(
                    select(Concept.id).where(
                        Concept.user_id == uid,
                        Concept.review_status == "confirmed",
                    )
                )
            ).all()
        )
        valid_starts = [cid for cid in starts if cid in confirmed_concepts]
        valid_targets = {cid for cid in targets if cid in confirmed_concepts}
        if not valid_starts or not valid_targets:
            return []

        edges = list(
            (
                await self.db.scalars(
                    select(ConceptEdge)
                    .where(
                        ConceptEdge.user_id == uid,
                        ConceptEdge.review_status == "confirmed",
                        ConceptEdge.edge_type.in_(selected_relations),
                    )
                    .order_by(ConceptEdge.confidence.desc(), ConceptEdge.id.asc())
                )
            ).all()
        )

        # Build bounded adjacency list honoring edge directionality.
        adjacency: dict[int, list[tuple[int, ConceptEdge, bool]]] = {}
        for edge in edges:
            src = int(edge.from_concept_id)
            dst = int(edge.to_concept_id)
            if src not in confirmed_concepts or dst not in confirmed_concepts or src == dst:
                continue
            undirected = str(edge.edge_type) in _UNDIRECTED_CONCEPT_RELATIONS
            if direction in ("outgoing", "both") or undirected:
                adjacency.setdefault(src, []).append((dst, edge, True))
            if direction in ("incoming", "both") or undirected:
                adjacency.setdefault(dst, []).append((src, edge, False))

        found: list[GraphPath] = []
        seen_signatures: set[tuple[int, ...]] = set()
        # Queue entries: (current_id, node_id_tuple, edge_tuple, score)
        queue: deque[tuple[int, tuple[int, ...], tuple[tuple[ConceptEdge, bool], ...], float]] = deque()
        for start_id in valid_starts:
            if start_id in valid_targets:
                sig = (start_id,)
                if sig not in seen_signatures:
                    seen_signatures.add(sig)
                    found.append(
                        GraphPath(
                            nodes=(GraphNodeRef("concept", start_id),),
                            edges=(),
                            score=1.0,
                            metadata={"backend": "sql"},
                        )
                    )
                continue
            queue.append((start_id, (start_id,), (), 1.0))

        # Bounded BFS expansion to guarantee deterministic performance even on dense graphs.
        max_expansions = 4000
        expansions = 0
        while queue and len(found) < bounded_limit * 4 and expansions < max_expansions:
            current, node_seq, edge_seq, score = queue.popleft()
            if len(edge_seq) >= bounded_depth:
                continue
            expansions += 1
            for neighbor, edge, traversed_forward in adjacency.get(current, ()):
                if neighbor in node_seq:
                    continue
                next_nodes = node_seq + (neighbor,)
                next_edges = edge_seq + ((edge, traversed_forward),)
                next_score = round(score * max(0.05, float(edge.confidence or 1.0)), 6)
                if neighbor in valid_targets:
                    if next_nodes not in seen_signatures:
                        seen_signatures.add(next_nodes)
                        found.append(
                            GraphPath(
                                nodes=tuple(GraphNodeRef("concept", cid) for cid in next_nodes),
                                edges=tuple(
                                    GraphEdgeRef(
                                        edge_type="concept_edge",
                                        edge_id=int(e.id),
                                        relation_type=str(e.edge_type),
                                        from_node=GraphNodeRef("concept", int(e.from_concept_id)),
                                        to_node=GraphNodeRef("concept", int(e.to_concept_id)),
                                        directed=str(e.edge_type) not in _UNDIRECTED_CONCEPT_RELATIONS,
                                        traversed_forward=fwd,
                                        confidence=float(e.confidence or 1.0),
                                    )
                                    for e, fwd in next_edges
                                ),
                                score=next_score,
                                metadata={"backend": "sql"},
                            )
                        )
                elif len(next_edges) < bounded_depth:
                    queue.append((neighbor, next_nodes, next_edges, next_score))

        found.sort(key=lambda p: (p.depth, -p.score, tuple(n.object_id for n in p.nodes)))
        return found[:bounded_limit]

    async def rebuild_user(self, *, user_id: int) -> dict[str, Any]:
        return {"backend": "sql", "user_id": int(user_id), "rebuilt": False, "authoritative": True}

    async def delete_source(self, *, user_id: int, source_key: str) -> dict[str, Any]:
        owned = await self.db.scalar(select(KnowledgeSource.id).where(KnowledgeSource.user_id == int(user_id), KnowledgeSource.source_key == str(source_key)))
        return {"backend": "sql", "deleted": False, "authoritative": True, "source_exists": owned is not None}

    async def health(self) -> dict[str, Any]:
        return {"ok": True, "backend": "sql", "authoritative": True}
