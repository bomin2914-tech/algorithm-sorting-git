"""
A_Star 네비게이션 도로망 최소 비용 연결(MST) 탐색 시각화 백엔드 서버
파일: main.py (Python FastAPI / Google Cloud Run 배포용)

주요 기능:
1. 시작 정점(출발 거점)에서 인접한 미방문 거점 중 최소 가중치(거리/시간) 간선을
   탐욕적으로 선택해 최소 신장 트리(MST)를 확장하는 프림(Prim) 알고리즘 구현
2. 각 단계(Step)별 상태 스냅샷(선택 간선, 방문 정점, key 비용 히스토그램, parent, 누적 비용) 생성
3. 단계별 실제 실행 소요 시간(elapsed_ms), 누적 연산 횟수, 시간 복잡도(O(E log V) / O(V^2)) 진행률 메타데이터 반환
4. Pydantic 입력값 검증 및 Google Apps Script 연동을 위한 CORS 미들웨어 구성
"""

import heapq
import math
import os
import time
from typing import Dict, List, Literal, Optional, Set, Tuple

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator, model_validator

# ==============================================================================
# 1. FastAPI 애플리케이션 및 CORS 설정
# ==============================================================================
app = FastAPI(
    title="A_Star 네비게이션 도로망 MST 탐색 API",
    description="주요 거점 간 최소 비용 도로망 연결 과정을 단계별 스냅샷과 히스토그램 데이터로 제공하는 FastAPI 서버",
    version="1.0.0",
)

# Google Apps Script 및 외부 웹 클라이언트에서 요청을 허용하기 위한 CORS 설정
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


# ==============================================================================
# 2. Pydantic 요청/응답 스키마 정의 및 입력값 검증
# ==============================================================================
class NodeInput(BaseModel):
    """도로망의 개별 거점(교차로·지점) 모델"""

    id: str = Field(..., min_length=1, max_length=50, description="거점 고유 ID")
    label: Optional[str] = Field(default=None, max_length=80, description="화면 표시용 거점 이름")
    x: Optional[float] = Field(default=None, description="시각화 X 좌표")
    y: Optional[float] = Field(default=None, description="시각화 Y 좌표")

    @field_validator("id")
    @classmethod
    def validate_node_id(cls, value: str) -> str:
        """거점 ID 앞뒤 공백을 제거하고 빈 문자열을 차단한다."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("거점 ID는 공백일 수 없습니다.")
        return cleaned

    @field_validator("label")
    @classmethod
    def normalize_label(cls, value: Optional[str]) -> Optional[str]:
        """라벨이 주어진 경우 공백을 정리한다."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned if cleaned else None


class EdgeInput(BaseModel):
    """두 거점을 연결하는 도로 간선 모델 (무방향 가중치 간선)"""

    u: str = Field(..., min_length=1, description="연결 거점 A ID")
    v: str = Field(..., min_length=1, description="연결 거점 B ID")
    weight: float = Field(..., gt=0, description="도로 가중치(거리 또는 이동 시간, 0 초과)")

    @field_validator("u", "v")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        """간선 양 끝 거점 ID의 공백을 제거한다."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("간선의 거점 ID는 공백일 수 없습니다.")
        return cleaned

    @model_validator(mode="after")
    def validate_no_self_loop(self) -> "EdgeInput":
        """동일 거점을 잇는 자기 순환 간선(self-loop)을 방지한다."""
        if self.u == self.v:
            raise ValueError(f"자기 자신을 연결하는 간선({self.u} -> {self.v})은 허용되지 않습니다.")
        return self


class RoadNetworkRequest(BaseModel):
    """도로망 MST 탐색 요청 모델"""

    nodes: List[NodeInput] = Field(..., min_length=1, max_length=100, description="거점 목록")
    edges: List[EdgeInput] = Field(default_factory=list, description="도로 간선 목록")
    start_node: str = Field(..., min_length=1, description="탐색을 시작할 출발 거점 ID")
    complexity_mode: Literal["O(E log V)", "O(V^2)"] = Field(
        default="O(E log V)",
        description="진행 상태 및 시간 복잡도 분석 기준 (우선순위 큐 vs 인접 행렬)",
    )

    @field_validator("start_node")
    @classmethod
    def validate_start_node(cls, value: str) -> str:
        """출발 거점 ID 공백을 제거한다."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("출발 거점(start_node)을 입력해 주세요.")
        return cleaned

    @model_validator(mode="after")
    def validate_graph_integrity(self) -> "RoadNetworkRequest":
        """정점 중복, 출발 거점 존재 여부, 간선 끝점 유효성을 검증한다."""
        node_ids: Set[str] = set()
        for node in self.nodes:
            if node.id in node_ids:
                raise ValueError(f"중복된 거점 ID가 존재합니다: '{node.id}'")
            node_ids.add(node.id)

        if self.start_node not in node_ids:
            raise ValueError(f"출발 거점 '{self.start_node}'이(가) 정점 목록에 존재하지 않습니다.")

        for edge in self.edges:
            if edge.u not in node_ids:
                raise ValueError(f"간선의 정점 '{edge.u}'이(가) 정점 목록에 존재하지 않습니다.")
            if edge.v not in node_ids:
                raise ValueError(f"간선의 정점 '{edge.v}'이(가) 정점 목록에 존재하지 않습니다.")

        return self


class SelectedEdge(BaseModel):
    """MST에 선택된 간선 정보"""

    u: str
    v: str
    weight: float


class KeyHistogramItem(BaseModel):
    """막대 히스토그램 시각화를 위한 정점별 최소 연결 비용 항목"""

    node: str
    label: str
    cost: Optional[float] = None  # None은 무한대(INF, 아직 도달 불가)를 의미
    is_inf: bool
    in_mst: bool
    updated: bool


class ComplexityProgress(BaseModel):
    """단계별 시간 복잡도 및 연산량 진행 상태 메타데이터"""

    mode: str
    vertex_count: int
    edge_count: int
    operations_count: int
    theoretical_elogv: float
    theoretical_v2: int
    progress_ratio_elogv: float
    progress_ratio_v2: float
    summary_text: str


class StepSnapshot(BaseModel):
    """탐색 알고리즘의 단일 단계(Step) 스냅샷"""

    step: int
    action: Literal["INIT", "SELECT_EDGE", "COMPLETE", "DISCONNECTED"]
    description: str
    current_node: Optional[str] = None
    selected_edge: Optional[SelectedEdge] = None
    visited: List[str]
    key: Dict[str, Optional[float]]
    key_array: List[KeyHistogramItem]
    parent: Dict[str, Optional[str]]
    total_cost: float
    selected_edges: List[SelectedEdge]
    candidate_edges: List[SelectedEdge]
    elapsed_ms: float
    cumulative_elapsed_ms: float
    operations: int
    complexity: ComplexityProgress


class MstSearchResponse(BaseModel):
    """도로망 최소 비용 연결 탐색 최종 응답"""

    algorithm: str
    start_node: str
    nodes: List[NodeInput]
    edges: List[EdgeInput]
    is_connected: bool
    unreachable_nodes: List[str]
    total_cost: float
    total_elapsed_ms: float
    total_operations: int
    steps: List[StepSnapshot]


# ==============================================================================
# 3. 보조 유틸리티 함수 (좌표 보완, 간선 정규화, 복잡도 계산)
# ==============================================================================
def ensure_node_coordinates(nodes: List[NodeInput]) -> List[NodeInput]:
    """
    시각화 좌표(x, y)가 누락된 정점들에 대해 원형(Circular) 레이아웃 좌표를 자동 부여한다.
    모든 정점에 이미 좌표가 있으면 원래 좌표를 유지한다.
    """
    total = len(nodes)
    center_x, center_y = 480.0, 270.0
    radius_x, radius_y = 320.0, 185.0

    normalized: List[NodeInput] = []
    for idx, node in enumerate(nodes):
        if node.x is not None and node.y is not None:
            normalized.append(
                NodeInput(
                    id=node.id,
                    label=node.label or node.id,
                    x=round(node.x, 2),
                    y=round(node.y, 2),
                )
            )
        else:
            # 시작 각도를 -90도(12시 방향)로 맞추어 균등 원형 배치
            angle = (2.0 * math.pi * idx / max(total, 1)) - (math.pi / 2.0)
            px = center_x + (radius_x * math.cos(angle) if total > 1 else 0.0)
            py = center_y + (radius_y * math.sin(angle) if total > 1 else 0.0)
            normalized.append(
                NodeInput(
                    id=node.id,
                    label=node.label or node.id,
                    x=round(px, 2),
                    y=round(py, 2),
                )
            )
    return normalized


def deduplicate_undirected_edges(edges: List[EdgeInput]) -> List[EdgeInput]:
    """
    동일 두 거점 사이에 여러 도로 간선이 입력된 경우
    최소 가중치(최단 거리/최소 시간) 도로만 남기도록 정규화한다.
    """
    best_edges: Dict[Tuple[str, str], EdgeInput] = {}
    for edge in edges:
        pair = (edge.u, edge.v) if edge.u < edge.v else (edge.v, edge.u)
        existing = best_edges.get(pair)
        if existing is None or edge.weight < existing.weight:
            best_edges[pair] = EdgeInput(u=pair[0], v=pair[1], weight=round(edge.weight, 4))
    return list(best_edges.values())


def build_complexity_metrics(
    mode: str,
    v_count: int,
    e_count: int,
    operations: int,
) -> ComplexityProgress:
    """
    현재까지의 누적 연산 횟수와 그래프 규모(V, E)를 바탕으로
    O(E log V) 및 O(V^2) 이론적 연산 상한 대비 진행 상태 값을 계산한다.
    """
    log_v = max(1.0, math.log2(max(v_count, 2)))
    bound_elogv = max(1.0, float(max(e_count, 1)) * log_v)
    bound_v2 = max(1, v_count * v_count)

    ratio_elogv = round(min(100.0, (operations / bound_elogv) * 100.0), 2)
    ratio_v2 = round(min(100.0, (operations / float(bound_v2)) * 100.0), 2)

    if mode == "O(E log V)":
        summary = f"O(E log V) 기준 {operations} / ~{round(bound_elogv, 1)} 연산 ({ratio_elogv}%)"
    else:
        summary = f"O(V²) 기준 {operations} / {bound_v2} 연산 ({ratio_v2}%)"

    return ComplexityProgress(
        mode=mode,
        vertex_count=v_count,
        edge_count=e_count,
        operations_count=operations,
        theoretical_elogv=round(bound_elogv, 2),
        theoretical_v2=bound_v2,
        progress_ratio_elogv=ratio_elogv,
        progress_ratio_v2=ratio_v2,
        summary_text=summary,
    )


def collect_candidate_edges(
    visited_set: Set[str],
    adjacency: Dict[str, List[Tuple[str, float]]],
) -> List[SelectedEdge]:
    """
    현재 MST 정점 집합(visited_set)에서 미방문 정점으로 연결되는
    모든 후보 간선(Frontier Edges) 목록을 가중치 오름차순으로 수집한다.
    """
    candidates: List[SelectedEdge] = []
    seen_pairs: Set[Tuple[str, str]] = set()

    for u in visited_set:
        for v, weight in adjacency.get(u, []):
            if v not in visited_set:
                pair = (u, v) if u < v else (v, u)
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    candidates.append(SelectedEdge(u=u, v=v, weight=weight))

    candidates.sort(key=lambda item: (item.weight, item.u, item.v))
    return candidates


def make_key_snapshot(
    nodes: List[NodeInput],
    key_map: Dict[str, float],
    visited_set: Set[str],
    updated_nodes: Set[str],
) -> Tuple[Dict[str, Optional[float]], List[KeyHistogramItem]]:
    """
    정점별 key 값 딕셔너리와 히스토그램 막대 그래프용 배열(key_array)을 생성한다.
    """
    serialized_key: Dict[str, Optional[float]] = {}
    histogram_items: List[KeyHistogramItem] = []

    for node in nodes:
        raw_val = key_map[node.id]
        is_inf = math.isinf(raw_val)
        cost_val = None if is_inf else round(raw_val, 4)
        serialized_key[node.id] = cost_val
        histogram_items.append(
            KeyHistogramItem(
                node=node.id,
                label=node.label or node.id,
                cost=cost_val,
                is_inf=is_inf,
                in_mst=(node.id in visited_set),
                updated=(node.id in updated_nodes),
            )
        )
    return serialized_key, histogram_items


# ==============================================================================
# 4. 핵심 알고리즘: 프림(Prim) 기반 최소 비용 도로망(MST) 단계별 스냅샷 생성기
# ==============================================================================
def run_mst_road_network_trace(request: RoadNetworkRequest) -> MstSearchResponse:
    """
    시작 거점에서 인접한 미방문 거점 중 최소 가중치 간선을 탐욕적으로 선택해
    최소 신장 트리(MST)를 확장하며 매 단계의 스냅샷을 기록한다.
    """
    nodes = ensure_node_coordinates(request.nodes)
    edges = deduplicate_undirected_edges(request.edges)
    start_node = request.start_node
    v_count = len(nodes)
    e_count = len(edges)

    # 무방향 인접 리스트 구성
    adjacency: Dict[str, List[Tuple[str, float]]] = {node.id: [] for node in nodes}
    for edge in edges:
        adjacency[edge.u].append((edge.v, edge.weight))
        adjacency[edge.v].append((edge.u, edge.weight))

    # 알고리즘 상태 초기화
    key_map: Dict[str, float] = {node.id: math.inf for node in nodes}
    parent_map: Dict[str, Optional[str]] = {node.id: None for node in nodes}
    visited_set: Set[str] = set()
    visited_order: List[str] = []
    selected_edges: List[SelectedEdge] = []
    total_cost = 0.0

    steps: List[StepSnapshot] = []
    cumulative_elapsed_ms = 0.0
    operations = 0

    # --------------------------------------------------------------------------
    # Step 0: 출발 거점 초기화 및 인접 도로 후보 갱신
    # --------------------------------------------------------------------------
    t0 = time.perf_counter()
    key_map[start_node] = 0.0
    visited_set.add(start_node)
    visited_order.append(start_node)
    operations += 1  # 시작 정점 초기화 연산

    # 우선순위 큐(Min-Heap): (가중치, 부모 정점, 목표 정점)
    min_heap: List[Tuple[float, str, str]] = []
    updated_in_step: Set[str] = {start_node}

    for neighbor, weight in adjacency[start_node]:
        operations += 1  # 인접 간선 비교 연산
        if weight < key_map[neighbor]:
            key_map[neighbor] = weight
            parent_map[neighbor] = start_node
            heapq.heappush(min_heap, (weight, start_node, neighbor))
            operations += 1  # 힙 삽입 및 key 갱신
            updated_in_step.add(neighbor)

    step0_elapsed = round((time.perf_counter() - t0) * 1000.0, 4)
    cumulative_elapsed_ms = round(cumulative_elapsed_ms + step0_elapsed, 4)
    key_dict, key_arr = make_key_snapshot(nodes, key_map, visited_set, updated_in_step)
    is_single_node = len(visited_set) == v_count

    steps.append(
        StepSnapshot(
            step=0,
            action="COMPLETE" if is_single_node else "INIT",
            description=(
                f"출발 거점 '{start_node}'에서 탐색을 시작하고 인접 도로의 최소 연결 비용(key)을 초기화했습니다."
                + (" 단일 거점 도로망으로 탐색이 완료되었습니다." if is_single_node else "")
            ),
            current_node=start_node,
            selected_edge=None,
            visited=list(visited_order),
            key=key_dict,
            key_array=key_arr,
            parent=dict(parent_map),
            total_cost=0.0,
            selected_edges=[],
            candidate_edges=collect_candidate_edges(visited_set, adjacency),
            elapsed_ms=step0_elapsed,
            cumulative_elapsed_ms=cumulative_elapsed_ms,
            operations=operations,
            complexity=build_complexity_metrics(request.complexity_mode, v_count, e_count, operations),
        )
    )

    # --------------------------------------------------------------------------
    # Step 1..N-1: 탐욕적 최소 가중치 간선 선택 및 MST 확장
    # --------------------------------------------------------------------------
    step_idx = 1
    while len(visited_set) < v_count:
        step_start = time.perf_counter()
        chosen_edge: Optional[SelectedEdge] = None

        if request.complexity_mode == "O(E log V)":
            # 우선순위 큐(Min-Heap)에서 아직 MST에 포함되지 않은 최소 비용 간선 추출
            while min_heap:
                weight, u, v = heapq.heappop(min_heap)
                operations += 1  # 힙 추출 연산
                if v not in visited_set:
                    chosen_edge = SelectedEdge(u=u, v=v, weight=round(weight, 4))
                    break
        else:
            # O(V^2) 방식: 미방문 정점 전체를 선형 탐색해 최소 key 정점 선택
            best_v: Optional[str] = None
            best_cost = math.inf
            for node in nodes:
                operations += 1  # 정점 스캔 비교 연산
                if node.id not in visited_set and key_map[node.id] < best_cost:
                    best_cost = key_map[node.id]
                    best_v = node.id
            if best_v is not None and parent_map[best_v] is not None:
                chosen_edge = SelectedEdge(
                    u=parent_map[best_v],  # type: ignore[arg-type]
                    v=best_v,
                    weight=round(best_cost, 4),
                )

        # 더 이상 연결 가능한 미방문 거점이 없으면 비연결 그래프로 종료
        if chosen_edge is None:
            unreachable = [n.id for n in nodes if n.id not in visited_set]
            disc_elapsed = round((time.perf_counter() - step_start) * 1000.0, 4)
            cumulative_elapsed_ms = round(cumulative_elapsed_ms + disc_elapsed, 4)
            key_dict, key_arr = make_key_snapshot(nodes, key_map, visited_set, set())
            steps.append(
                StepSnapshot(
                    step=step_idx,
                    action="DISCONNECTED",
                    description=f"연결 가능한 도로가 더 이상 없습니다. 미연결 거점({', '.join(unreachable)})을 제외하고 탐색을 종료합니다.",
                    current_node=None,
                    selected_edge=None,
                    visited=list(visited_order),
                    key=key_dict,
                    key_array=key_arr,
                    parent=dict(parent_map),
                    total_cost=round(total_cost, 4),
                    selected_edges=list(selected_edges),
                    candidate_edges=[],
                    elapsed_ms=disc_elapsed,
                    cumulative_elapsed_ms=cumulative_elapsed_ms,
                    operations=operations,
                    complexity=build_complexity_metrics(request.complexity_mode, v_count, e_count, operations),
                )
            )
            break

        # 선택된 간선의 목표 거점(chosen_edge.v)을 MST에 편입
        next_node = chosen_edge.v
        visited_set.add(next_node)
        visited_order.append(next_node)
        selected_edges.append(chosen_edge)
        total_cost = round(total_cost + chosen_edge.weight, 4)

        # 새로 편입된 거점의 인접 도로를 검사하여 미방문 거점의 최소 key 갱신
        updated_in_step = {next_node}
        for neighbor, weight in adjacency[next_node]:
            operations += 1  # 인접 간선 비교 연산
            if neighbor not in visited_set and weight < key_map[neighbor]:
                key_map[neighbor] = weight
                parent_map[neighbor] = next_node
                updated_in_step.add(neighbor)
                if request.complexity_mode == "O(E log V)":
                    heapq.heappush(min_heap, (weight, next_node, neighbor))
                    operations += 1  # 힙 삽입 연산

        step_elapsed = round((time.perf_counter() - step_start) * 1000.0, 4)
        cumulative_elapsed_ms = round(cumulative_elapsed_ms + step_elapsed, 4)
        key_dict, key_arr = make_key_snapshot(nodes, key_map, visited_set, updated_in_step)
        is_final_step = len(visited_set) == v_count

        steps.append(
            StepSnapshot(
                step=step_idx,
                action="COMPLETE" if is_final_step else "SELECT_EDGE",
                description=(
                    f"도로 ({chosen_edge.u} ↔ {chosen_edge.v}, 비용 {chosen_edge.weight})를 선택해 "
                    f"'{next_node}' 거점을 연결했습니다."
                    + (" 모든 거점의 최소 비용 연결(MST)이 완료되었습니다." if is_final_step else "")
                ),
                current_node=next_node,
                selected_edge=chosen_edge,
                visited=list(visited_order),
                key=key_dict,
                key_array=key_arr,
                parent=dict(parent_map),
                total_cost=total_cost,
                selected_edges=list(selected_edges),
                candidate_edges=collect_candidate_edges(visited_set, adjacency),
                elapsed_ms=step_elapsed,
                cumulative_elapsed_ms=cumulative_elapsed_ms,
                operations=operations,
                complexity=build_complexity_metrics(request.complexity_mode, v_count, e_count, operations),
            )
        )
        step_idx += 1

    unreachable_nodes = [n.id for n in nodes if n.id not in visited_set]

    return MstSearchResponse(
        algorithm="Prim MST (A_Star Road Network Minimum Cost Explorer)",
        start_node=start_node,
        nodes=nodes,
        edges=edges,
        is_connected=(len(unreachable_nodes) == 0),
        unreachable_nodes=unreachable_nodes,
        total_cost=round(total_cost, 4),
        total_elapsed_ms=cumulative_elapsed_ms,
        total_operations=operations,
        steps=steps,
    )


# ==============================================================================
# 5. API 라우트 엔드포인트 정의
# ==============================================================================
@app.get("/", summary="서비스 상태 확인")
@app.get("/health", summary="Cloud Run 헬스 체크")
def health_check() -> Dict[str, str]:
    """서버 동작 여부를 확인하는 헬스 체크 엔드포인트"""
    return {
        "status": "ok",
        "service": "A_Star Road Network MST Visualizer API",
    }


@app.post("/api/mst/trace", response_model=MstSearchResponse, summary="최소 비용 도로망 MST 단계별 탐색")
def trace_road_network_mst(payload: RoadNetworkRequest) -> MstSearchResponse:
    """
    클라이언트(GAS)로부터 거점과 도로 간선 데이터를 받아
    단계별 MST 확장 스냅샷 및 히스토그램·메타데이터를 반환한다.
    """
    try:
        return run_mst_road_network_trace(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"탐색 처리 중 서버 오류가 발생했습니다: {exc}") from exc


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8080"))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=True)
