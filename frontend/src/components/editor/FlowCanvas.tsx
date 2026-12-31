import { createContext, useContext } from "react";
import {
  Background,
  BackgroundVariant,
  type Connection,
  Controls,
  Handle,
  MiniMap,
  Position,
  ReactFlow,
} from "@xyflow/react";
import { BlockDef, Validation } from "../../api";
import { Icon } from "../ui";
import { categoryMeta, edgeLabel } from "../../lib/graph";
import { useI18n } from "../../i18n";

const DeleteBlockContext = createContext<(nodeId: string) => void>(() => {});

function BlockNode({ id, data, selected }: any) {
  const { t, statusLabel, blockLabel, categoryLabel, portLabel } = useI18n();
  const def: BlockDef | undefined = data.def;
  const status = data.status || "";
  const onDelete = useContext(DeleteBlockContext);
  if (!def) {
    return <div className="block-node">{t("canvas.unknownBlock", { type: data.blockType })}</div>;
  }
  const cat = categoryMeta(def.category);
  const draft = Boolean(data.draft);
  return (
    <div className={`block-node cat-${cat.key} ${selected ? "selected" : ""} status-${status} ${draft ? "draft" : ""}`}>
      <div className="block-head">
        <span className="block-cat">
          <span className="cat-dot" />
          {categoryLabel(def.category)}
        </span>
        <div className="block-head-right">
          {draft && <span className="draft-badge">{t("canvas.draft")}</span>}
          {!draft && status && (
            <span className={`node-status ${status}`}>
              <span className="status-dot" />
              {statusLabel(status)}
            </span>
          )}
          <button
            type="button"
            className="block-delete"
            title={t("canvas.deleteBlock")}
            aria-label={t("canvas.deleteBlock")}
            onMouseDown={(e) => e.stopPropagation()}
            onClick={(e) => {
              e.stopPropagation();
              onDelete(id);
            }}
          >
            <Icon name="close" size={12} />
          </button>
        </div>
      </div>
      <div className="block-main">
        <span className="block-icon">
          <Icon name={cat.icon} size={15} />
        </span>
        <div className="block-title">{blockLabel(def)}</div>
      </div>
      {data.stale && <div className="block-stale">{t("canvas.stale")}</div>}
      {data.error && (
        <div className="block-error" title={data.error}>
          {data.error}
        </div>
      )}
      <div className="ports">
        <div className="ports-col left">
          {def.inputs.map((p) => (
            <div className="port-row" key={p.name}>
              <Handle type="target" position={Position.Left} id={p.name} className="port-handle" />
              <span>{portLabel(def.type, p)}</span>
            </div>
          ))}
          {def.inputs.length === 0 && <span className="port-none">{t("canvas.noInputs")}</span>}
        </div>
        <div className="ports-col right">
          {def.outputs.map((p) => (
            <div className="port-row" key={p.name}>
              <span>{portLabel(def.type, p)}</span>
              <Handle type="source" position={Position.Right} id={p.name} className="port-handle" />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

const nodeTypes = { block: BlockNode };

export default function FlowCanvas({
  nodes,
  edges,
  validation,
  onNodesChange,
  onEdgesChange,
  onConnect,
  onBeforeDelete,
  onSelectNode,
  onSelectEdge,
  onDeleteEdge,
  onPaneClick,
  onDelete,
  onNodeDragStop,
  isValidConnection,
  deleteNodeById,
}: {
  nodes: any[];
  edges: any[];
  validation: Validation | null;
  onNodesChange: (changes: any) => void;
  onEdgesChange: (changes: any) => void;
  onConnect: (conn: Connection) => void;
  onBeforeDelete: () => Promise<boolean>;
  onSelectNode: (id: string) => void;
  onSelectEdge: (id: string) => void;
  onDeleteEdge: (edgeId: string) => void;
  onPaneClick: () => void;
  onDelete: (params: any) => void;
  onNodeDragStop: () => void;
  isValidConnection: (conn: any) => boolean;
  deleteNodeById: (nodeId: string) => void;
}) {
  const { t, plural } = useI18n();
  const localizedEdges = edges.map((e) => (e.data ? { ...e, label: edgeLabel(e.data) ?? e.label } : e));
  return (
          <div className="canvas-wrap">
            <div className="canvas-meta">
              <span className={`canvas-validity ${validation ? (validation.ok ? "ok" : "bad") : ""}`}>
                <Icon name={validation?.ok ? "check" : "alert"} size={14} />
                {validation ? (validation.ok ? t("canvas.valid") : t("canvas.errors")) : t("canvas.checking")}
              </span>
              <span className="canvas-meta-sep" />
              <span>{plural("blocks", nodes.length)}</span>
              <span className="canvas-meta-sep" />
              <span>{plural("edges", edges.length)}</span>
              {nodes.some((n: any) => n.data?.draft) && (
                <>
                  <span className="canvas-meta-sep" />
                  <span className="muted">{t("canvas.drafts", { count: nodes.filter((n: any) => n.data?.draft).length })}</span>
                </>
              )}
            </div>
            <DeleteBlockContext.Provider value={deleteNodeById}>
              <ReactFlow
                nodes={nodes}
                edges={localizedEdges}
                onNodesChange={onNodesChange}
                onEdgesChange={onEdgesChange}
                onBeforeDelete={onBeforeDelete}
                onConnect={onConnect}
                onNodeClick={(_e, node) => onSelectNode(node.id)}
                onEdgeClick={(_e, edge) => onSelectEdge(edge.id)}
                onEdgeDoubleClick={(_e, edge) => onDeleteEdge(edge.id)}
                onPaneClick={onPaneClick}
                onDelete={onDelete}
                onNodeDragStop={onNodeDragStop}
                isValidConnection={isValidConnection}
                nodeTypes={nodeTypes}
                fitView
                fitViewOptions={{ padding: 0.08, maxZoom: 1 }}
                minZoom={0.2}
                maxZoom={1.8}
                deleteKeyCode={["Backspace", "Delete"]}
                connectionLineStyle={{ stroke: "#6e9eff", strokeWidth: 1.8 }}
                proOptions={{ hideAttribution: true }}
              >
                <Background variant={BackgroundVariant.Dots} gap={22} size={1.3} color="#2b3a5a" />
                <Controls />
                <MiniMap pannable zoomable nodeColor="#3d507a" nodeStrokeColor="#5f78ad" maskColor="rgba(8,12,23,0.72)" />
              </ReactFlow>
            </DeleteBlockContext.Provider>
          </div>
  );
}
