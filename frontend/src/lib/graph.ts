import { MarkerType } from "@xyflow/react";
import { BlockDef, Graph, GraphEdge, GraphNode, Run, Validation } from "../api";

const CATEGORY_META: Record<string, { key: string; icon: string }> = {
  "Источники данных": { key: "sources", icon: "database" },
  "Подготовка данных": { key: "prep", icon: "sliders" },
  "Совмещение и выборка": { key: "combine", icon: "merge" },
  "Модели и оценка": { key: "model", icon: "cpu" },
  "Служебные": { key: "utility", icon: "flag" },
};

export function categoryMeta(category: string) {
  return CATEGORY_META[category] || { key: "default", icon: "workflow" };
}

export function plural(count: number, one: string, few: string, many: string): string {
  const mod10 = count % 10;
  const mod100 = count % 100;
  if (mod10 === 1 && mod100 !== 11) return `${count} ${one}`;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return `${count} ${few}`;
  return `${count} ${many}`;
}

export function statusLabel(status: string): string {
  const map: Record<string, string> = {
    pending: "ожидает",
    queued: "в очереди",
    running: "выполняется",
    success: "готово",
    cached: "из кэша",
    failed: "ошибка",
    skipped: "пропущен",
    cancelled: "остановлен",
  };
  return map[status] || status;
}

export function toFlowNode(n: GraphNode, defs: Record<string, BlockDef>) {
  const def = defs[n.type];
  const params: Record<string, any> = {};
  if (def) {
    for (const f of def.fields) params[f.key] = f.default;
  }
  Object.assign(params, n.params || {});
  return {
    id: n.id,
    type: "block",
    position: { x: n.position?.x ?? 0, y: n.position?.y ?? 0 },
    data: { blockType: n.type, def, params, draft: Boolean(n.draft) },
  };
}

export function formatCell(v: unknown): string {
  if (v === null || v === undefined) return "NULL";
  if (typeof v === "number" && !Number.isInteger(v)) {
    return String(Number(v.toFixed(4)));
  }
  return String(v);
}

export function columnsLabel(count: number): string {
  const mod10 = count % 10;
  const mod100 = count % 100;
  const word = mod10 === 1 && mod100 !== 11 ? "колонка" : mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14) ? "колонки" : "колонок";
  return `${count} ${word}`;
}

export function edgeRowsOf(data: any) {
  return {
    rows_mode: data?.rows_mode || "all",
    row_limit: data?.row_limit ?? null,
    row_offset: data?.row_offset ?? 0,
    row_filter: data?.row_filter || "",
  };
}

export function edgeLabel(data: any): string | undefined {
  const parts: string[] = [];
  if (Array.isArray(data?.columns) && data.columns.length) parts.push(columnsLabel(data.columns.length));
  const rows = edgeRowsOf(data);
  if (rows.rows_mode === "first" && rows.row_limit) parts.push(`первые ${rows.row_limit}`);
  else if (rows.rows_mode === "range" && rows.row_limit) parts.push(`${rows.row_limit} с ${rows.row_offset || 0}`);
  else if (rows.rows_mode === "filter") parts.push("фильтр строк");
  return parts.length ? parts.join(" · ") : undefined;
}

export function toFlowEdge(e: GraphEdge) {
  const cols = e.columns && e.columns.length ? e.columns : null;
  const data = {
    columns: cols,
    rows_mode: e.rows_mode || "all",
    row_limit: e.row_limit ?? null,
    row_offset: e.row_offset ?? 0,
    row_filter: e.row_filter || "",
  };
  return {
    id: e.id,
    source: e.source,
    target: e.target,
    sourceHandle: e.sourceHandle,
    targetHandle: e.targetHandle,
    data,
    label: edgeLabel(data),
    labelStyle: { fill: "#aab9d8", fontSize: 10, fontWeight: 600 },
    labelBgStyle: { fill: "#0d1527", stroke: "#263655", strokeWidth: 1 },
    labelBgPadding: [6, 3] as [number, number],
    labelBgBorderRadius: 6,
    markerEnd: { type: MarkerType.ArrowClosed, color: "#6880b0", width: 16, height: 16 },
    style: { stroke: "#4c608c", strokeWidth: 1.6 },
  };
}

export function toApiGraph(nodes: any[], edges: any[]): Graph {
  return {
    nodes: nodes.map((n) => ({
      id: n.id,
      type: n.data.blockType,
      params: n.data.params || {},
      position: { x: n.position.x, y: n.position.y },
      ...(n.data.draft ? { draft: true } : {}),
    })),
    edges: edges.map((e) => ({
      id: e.id,
      source: e.source,
      sourceHandle: e.sourceHandle || "out",
      target: e.target,
      targetHandle: e.targetHandle || "in",
      columns: e.data?.columns && e.data.columns.length ? e.data.columns : null,
      ...edgeRowsOf(e.data),
    })),
  };
}

export function decorateNodes(nodesArg: any[], validation: Validation | null, run: Run | null) {
  const errorsByNode: Record<string, string[]> = {};
  const errorsByEdge: Record<string, string[]> = {};
  if (validation) {
    for (const e of validation.errors) {
      if (e.node_id) (errorsByNode[e.node_id] ||= []).push(e.message);
      if (e.edge_id) (errorsByEdge[e.edge_id] ||= []).push(e.message);
    }
  }
  return {
    nodes: nodesArg.map((n) => {
      const rn = n.data.draft ? undefined : run?.nodes?.[n.id];
      const runError = rn?.status === "failed" ? rn.error || "Ошибка запуска" : undefined;
      const validationError = n.data.draft ? undefined : errorsByNode[n.id]?.join("; ");
      return {
        ...n,
        data: {
          ...n.data,
          error: runError || validationError || undefined,
          validationError,
          status: rn?.status,
          stale: rn?.stale,
          schema: n.data.draft ? undefined : validation?.schemas?.[n.id],
        },
      };
    }),
  };
}

export function decorateEdges(edgesArg: any[], validation: Validation | null) {
  const errorsByEdge: Record<string, string[]> = {};
  if (validation) {
    for (const e of validation.errors) {
      if (e.edge_id) (errorsByEdge[e.edge_id] ||= []).push(e.message);
    }
  }
  return edgesArg.map((e) => {
    const error = errorsByEdge[e.id]?.join("; ");
    return {
      ...e,
      className: error ? "edge-error" : undefined,
      data: { ...e.data, error },
      style: error ? { stroke: "#ef6b7a", strokeWidth: 2 } : { stroke: "#4c608c", strokeWidth: 1.6 },
      markerEnd: error
        ? { ...(e.markerEnd || {}), color: "#ef6b7a" }
        : { type: MarkerType.ArrowClosed, color: "#6880b0", width: 16, height: 16 },
      labelStyle: error
        ? { ...(e.labelStyle || {}), fill: "#ffadb6" }
        : { fill: "#aab9d8", fontSize: 10, fontWeight: 600 },
    };
  });
}
