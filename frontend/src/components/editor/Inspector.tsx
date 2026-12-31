import { useEffect, useRef, useState } from "react";
import { BlockDef, Connection as DbConnection, DatasetInfo, FieldDef, SavedModel, Schema, Validation } from "../../api";
import { Icon } from "../ui";
import { categoryMeta, edgeRowsOf } from "../../lib/graph";
import { tGlobal, useI18n } from "../../i18n";

function schemaSummary(schema: Schema | undefined) {
  if (!schema) return null;
  if (Array.isArray(schema)) {
    return (
      <div className="schema-table">
        {schema.map((c) => (
          <div className="schema-row" key={c.name}>
            <span className="schema-name">{c.name}</span>
            <span className="schema-type">{c.type}</span>
          </div>
        ))}
      </div>
    );
  }
  return (
    <div className="schema-model">
      <div>
        <span className="muted">{tGlobal("inspector.model")}</span> {schema.model_type} ({schema.task})
      </div>
      <div>
        <span className="muted">{tGlobal("inspector.target")}</span> {schema.target}
      </div>
      <div>
        <span className="muted">{tGlobal("inspector.features")}</span> {schema.features.join(", ")}
      </div>
    </div>
  );
}

function NodeInspector({
  node,
  def,
  validation,
  connections,
  models,
  datasets,
  datasetsLoading,
  datasetsError,
  onParam,
  onToggleDraft,
  onRunToNode,
  onRefreshCheckpoint,
  onDelete,
  running,
}: {
  node: any;
  def: BlockDef;
  validation: Validation | null;
  connections: DbConnection[];
  models: SavedModel[];
  datasets: DatasetInfo[];
  datasetsLoading: boolean;
  datasetsError: string;
  onParam: (key: string, value: any) => void;
  onToggleDraft: () => void;
  onRunToNode: () => void;
  onRefreshCheckpoint: () => void;
  onDelete: () => void;
  running: boolean;
}) {
  const { t, blockLabel, blockDescription, portLabel } = useI18n();
  const schemaByPort = validation?.schemas?.[node.id] || {};
  const cat = categoryMeta(def.category);
  return (
    <div className="inspector-content">
      <div className="inspector-head">
        <div className="inspector-heading">
          <span className={`inspector-block-icon cat-${cat.key}`}>
            <Icon name={cat.icon} size={18} />
          </span>
          <div>
            <h3>{blockLabel(def)}</h3>
            <p className="muted small">{blockDescription(def)}</p>
          </div>
        </div>
        <button
          type="button"
          className="ghost small inspector-delete"
          title={t("inspector.deleteTitle")}
          onClick={onDelete}
          disabled={running}
        >
          <Icon name="trash" size={14} />
          {t("inspector.delete")}
        </button>
      </div>
      <div className="node-id muted small">ID · {node.id}</div>
      {node.data.draft ? (
        <div className="box draft-box">
          <div><strong>{t("inspector.draftStrong")}</strong> {t("inspector.draftText")}</div>
          <button type="button" className="small primary" onClick={onToggleDraft} disabled={running}>
            {t("inspector.includeRun")}
          </button>
        </div>
      ) : (
        <button type="button" className="ghost small draft-toggle" onClick={onToggleDraft} disabled={running}>
          {t("inspector.makeDraft")}
        </button>
      )}
      {!node.data.draft && node.data.error && <div className="box error">{node.data.error}</div>}
      {!node.data.draft && node.data.stale && (
        <div className="box warn">{t("inspector.staleWarn")}</div>
      )}

      <div className="section-title">{t("inspector.params")}</div>
      {def.fields.length === 0 && <div className="muted small">{t("inspector.noParams")}</div>}
      {def.fields.map((f) => (
        <FieldInput
          key={`${node.id}:${f.key}`}
          blockType={def.type}
          field={f}
          value={node.data.params[f.key]}
          connections={connections}
          models={models}
          datasets={datasets}
          datasetsLoading={datasetsLoading}
          datasetsError={datasetsError}
          onChange={(v) => onParam(f.key, v)}
        />
      ))}

      {!node.data.draft && (
        <div className="run-to-node">
          <button className="primary small" onClick={onRunToNode} disabled={running}>
            {t("inspector.runToNode")}
          </button>
          {def.type === "checkpoint" && (
            <button className="small" onClick={onRefreshCheckpoint} disabled={running}>
              {t("inspector.refreshCheckpoint")}
            </button>
          )}
        </div>
      )}
      <div className="muted small">{t("inspector.deleteHint")}</div>

      <div className="section-title">{t("inspector.outputSchemas")}</div>
      {def.outputs.map((p) => (
        <div className="schema-block" key={p.name}>
          <div className="schema-port">{portLabel(def.type, p)}</div>
          {schemaByPort[p.name] ? schemaSummary(schemaByPort[p.name]) : <div className="muted small">{t("inspector.noSchema")}</div>}
        </div>
      ))}
    </div>
  );
}

function FieldInput({
  blockType,
  field,
  value,
  connections,
  models,
  datasets,
  datasetsLoading,
  datasetsError,
  onChange,
}: {
  blockType: string;
  field: FieldDef;
  value: any;
  connections: DbConnection[];
  models: SavedModel[];
  datasets: DatasetInfo[];
  datasetsLoading: boolean;
  datasetsError: string;
  onChange: (v: any) => void;
}) {
  const { t, fieldLabel, fieldPlaceholder, optionLabel } = useI18n();
  const placeholder = fieldPlaceholder(blockType, field);
  const isDataset = field.type === "dataset" || (blockType === "file_source" && field.key === "dataset_id");
  const currentDataset = String(value ?? "");
  const datasetExists = datasets.some((dataset) => dataset.id === currentDataset);
  const datasetUnavailable = isDataset && Boolean(currentDataset) && !datasetExists;
  const datasetMissing = datasetUnavailable && !datasetsLoading && !datasetsError;
  return (
    <label className="field">
      <span className="field-label">{fieldLabel(blockType, field)}</span>
      {isDataset ? (
        <>
          <select value={currentDataset} onChange={(e) => onChange(e.target.value)}>
            <option value="">{t("datasets.inspectorSelect")}</option>
            {datasetUnavailable && (
              <option value={currentDataset}>
                {currentDataset} — {t("datasets.inspectorMissing")}
              </option>
            )}
            {datasets.map((dataset) => (
              <option key={dataset.id} value={dataset.id}>
                {dataset.name ? `${dataset.name} (${dataset.id})` : dataset.id} · {String(dataset.format || "").toUpperCase()} · {dataset.rows}
              </option>
            ))}
          </select>
          {datasetsLoading && <span className="muted small">{t("datasets.inspectorLoading")}</span>}
          {!datasetsLoading && datasetsError && <span className="error-text small">{datasetsError}</span>}
          {!datasetsLoading && !datasetsError && !datasets.length && (
            <span className="muted small">{t("datasets.inspectorEmpty")}</span>
          )}
          {datasetMissing && <span className="box warn small">{t("datasets.inspectorMissing")}</span>}
        </>
      ) : field.type === "textarea" || field.type === "json" ? (
        <textarea
          className={field.type === "json" ? "mono" : ""}
          rows={field.type === "json" ? 3 : 4}
          value={value ?? ""}
          placeholder={placeholder}
          onChange={(e) => onChange(e.target.value)}
        />
      ) : field.type === "select" ? (
        <select value={value ?? ""} onChange={(e) => onChange(e.target.value)}>
          {(field.options || []).map((o) => (
            <option key={o.value} value={o.value}>
              {optionLabel(blockType, field, o)}
            </option>
          ))}
        </select>
      ) : field.type === "connection" ? (
        <select value={value ?? ""} onChange={(e) => onChange(e.target.value)}>
          <option value="">{t("inspector.selectConnection")}</option>
          {connections.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name} ({c.kind})
            </option>
          ))}
        </select>
      ) : field.type === "model" ? (
        <select value={value ?? ""} onChange={(e) => onChange(e.target.value)}>
          <option value="">{t("inspector.selectModel")}</option>
          {models.map((m) => (
            <option key={m.id} value={m.id}>
              {m.id} · {m.name}
            </option>
          ))}
        </select>
      ) : field.type === "model_types" ? (
        <div className="multi-options">
          {(field.options || []).map((o) => {
            const selected = String(value ?? "")
              .split(",")
              .map((x) => x.trim())
              .filter(Boolean);
            const active = selected.includes(o.value);
            return (
              <button
                key={o.value}
                type="button"
                className={`multi-option${active ? " active" : ""}`}
                onClick={() => {
                  const next = active
                    ? selected.filter((x) => x !== o.value)
                    : [...selected, o.value];
                  onChange(next.join(","));
                }}
              >
                {optionLabel(blockType, field, o)}
              </button>
            );
          })}
        </div>
      ) : field.type === "number" ? (
        <NumberField value={value} placeholder={placeholder} onChange={onChange} />
      ) : (
        <input
          type="text"
          value={value ?? ""}
          placeholder={placeholder}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
    </label>
  );
}

function NumberField({
  value,
  placeholder,
  onChange,
}: {
  value: any;
  placeholder?: string;
  onChange: (v: number) => void;
}) {
  const [text, setText] = useState(value === undefined || value === null ? "" : String(value));
  useEffect(() => {
    setText((prev) => {
      if (prev !== "" && Number(prev) === Number(value)) return prev;
      return value === undefined || value === null ? "" : String(value);
    });
  }, [value]);
  return (
    <input
      type="number"
      step="any"
      value={text}
      placeholder={placeholder}
      onChange={(e) => {
        const raw = e.target.value;
        setText(raw);
        if (raw.trim() === "") return;
        const num = Number(raw);
        if (Number.isFinite(num)) onChange(num);
      }}
      onBlur={() => {
        const raw = text.trim();
        if (raw === "") {
          setText(value === undefined || value === null ? "" : String(value));
          return;
        }
        const num = Number(raw);
        if (Number.isFinite(num)) onChange(num);
        else setText(value === undefined || value === null ? "" : String(value));
      }}
    />
  );
}

function EdgeInspector({
  edge,
  nodes,
  validation,
  onColumns,
  onRows,
  onDelete,
}: {
  edge: any;
  nodes: any[];
  validation: Validation | null;
  onColumns: (cols: string[] | null) => void;
  onRows: (patch: Record<string, any>) => void;
  onDelete: () => void;
}) {
  const { t, blockLabel } = useI18n();
  const srcNode = nodes.find((n) => n.id === edge.source);
  const dstNode = nodes.find((n) => n.id === edge.target);
  const srcHandle = edge.sourceHandle || "out";
  const rawSchema = validation?.schemas?.[edge.source]?.[srcHandle];
  const srcPortType = srcNode?.data?.def?.outputs?.find((p: any) => p.name === srcHandle)?.type;
  const isTable = srcPortType ? srcPortType === "table" : Array.isArray(rawSchema);
  const allCols: { name: string; type: string }[] = Array.isArray(rawSchema) ? (rawSchema as any) : [];
  const stored = edge.data?.columns;
  const isAll = !stored || stored.length === 0;
  const current: string[] = isAll ? allCols.map((c) => c.name) : stored;
  const knownSelected = allCols.filter((c) => current.includes(c.name)).map((c) => c.name);
  const checkedCount = isAll ? allCols.length : knownSelected.length;
  const rows = edgeRowsOf(edge.data);
  const [filterDraft, setFilterDraft] = useState(rows.row_filter || "");
  const [offsetDraft, setOffsetDraft] = useState(rows.row_offset ?? 0);
  const onRowsRef = useRef(onRows);
  onRowsRef.current = onRows;
  const filterTimerRef = useRef<number | null>(null);

  useEffect(() => {
    setFilterDraft(rows.row_filter || "");
    setOffsetDraft(rows.row_offset ?? 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [edge.id, rows.rows_mode]);

  useEffect(() => {
    if (rows.rows_mode !== "filter") return;
    if (filterDraft === (rows.row_filter || "")) return;
    const timer = window.setTimeout(() => {
      filterTimerRef.current = null;
      onRowsRef.current({ row_filter: filterDraft });
    }, 500);
    filterTimerRef.current = timer;
    return () => {
      window.clearTimeout(timer);
      if (filterTimerRef.current === timer) filterTimerRef.current = null;
    };
  }, [filterDraft, rows.rows_mode, rows.row_filter, edge.id]);

  const commitFilter = () => {
    if (filterTimerRef.current !== null) {
      window.clearTimeout(filterTimerRef.current);
      filterTimerRef.current = null;
    }
    if (filterDraft !== (rows.row_filter || "")) onRowsRef.current({ row_filter: filterDraft });
  };

  const toggle = (name: string) => {
    const base = isAll ? allCols.map((c) => c.name) : knownSelected;
    const checked = base.includes(name);
    const next = checked
      ? base.filter((c) => c !== name)
      : allCols.map((c) => c.name).filter((c) => base.includes(c) || c === name);
    if (allCols.length > 0 && next.length === 0) return;
    if (next.length === allCols.length) onColumns(null);
    else onColumns(next);
  };

  return (
    <div className="inspector-content">
      <div className="inspector-head">
        <div>
          <h3>{t("inspector.edgeTitle")}</h3>
          <p className="muted small">
            {srcNode?.data?.def ? blockLabel(srcNode.data.def) : edge.source} → {dstNode?.data?.def ? blockLabel(dstNode.data.def) : edge.target}
          </p>
        </div>
        <button
          type="button"
          className="danger small inspector-delete"
          title={t("inspector.deleteEdgeTitle")}
          onClick={onDelete}
        >
          {t("inspector.deleteEdge")}
        </button>
      </div>
      <div className="muted small">
        {edge.sourceHandle} → {edge.targetHandle}
      </div>
      <div className="hint-row">
        <span>{t("inspector.edgeDeleteHint")}</span>
      </div>
      {edge.data?.error && <div className="box error">{edge.data.error}</div>}
      {isTable && (
        <>
          <div className="section-title">{t("inspector.rowsTitle")}</div>
          <div className="form-grid edge-rows-grid">
            <label className="field">
              <span className="field-label">{t("inspector.rowsMode")}</span>
              <select
                value={rows.rows_mode}
                onChange={(e) => {
                  const mode = e.target.value;
                  setFilterDraft("");
                  setOffsetDraft(0);
                  if (mode === "all") {
                    onRows({ rows_mode: mode, row_limit: null, row_offset: 0, row_filter: "" });
                  } else if (mode === "filter") {
                    onRows({ rows_mode: mode, row_limit: null, row_offset: 0, row_filter: "" });
                  } else if (mode === "first") {
                    onRows({ rows_mode: mode, row_limit: rows.row_limit || 100, row_offset: 0, row_filter: "" });
                  } else {
                    onRows({ rows_mode: mode, row_limit: rows.row_limit || 100, row_offset: 0, row_filter: "" });
                  }
                }}
              >
                <option value="all">{t("inspector.rowsAll")}</option>
                <option value="first">{t("inspector.rowsFirst")}</option>
                <option value="range">{t("inspector.rowsRange")}</option>
                <option value="filter">{t("inspector.rowsFilter")}</option>
              </select>
            </label>
            {(rows.rows_mode === "first" || rows.rows_mode === "range") && (
              <label className="field">
                <span className="field-label">{t("inspector.rowsCount")}</span>
                <input
                  type="number"
                  min={1}
                  value={rows.row_limit ?? ""}
                  onChange={(e) =>
                    onRows({ row_limit: e.target.value === "" ? null : Number(e.target.value) })
                  }
                  placeholder="100"
                />
              </label>
            )}
            {rows.rows_mode === "range" && (
              <label className="field">
                <span className="field-label">{t("inspector.rowsOffset")}</span>
                <input
                  type="number"
                  min={0}
                  value={offsetDraft}
                  onChange={(e) => {
                    const value = Number(e.target.value || 0);
                    setOffsetDraft(value);
                    onRows({ row_offset: value });
                  }}
                />
              </label>
            )}
            {rows.rows_mode === "filter" && (
              <label className="field span-2">
                <span className="field-label">{t("inspector.rowsWhere")}</span>
                <input
                  value={filterDraft}
                  onChange={(e) => setFilterDraft(e.target.value)}
                  onBlur={commitFilter}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") commitFilter();
                  }}
                  placeholder="amount > 100 AND region = 'North'"
                />
              </label>
            )}
          </div>
          {rows.rows_mode === "filter" && (
            <div className="muted small edge-script-hint">
              {t("inspector.rowsWhereHint")} <code>amount &gt; 100</code>, <code>lower(region) = 'north'</code>, <code>amount BETWEEN 10 AND 50</code>.
            </div>
          )}
        </>
      )}
      <div className="section-title">{t("inspector.downstreamColumns")}</div>
      {isTable && allCols.length > 0 ? (
        <>
          <div className="edge-columns">
            {allCols.map((c) => (
              <label className="check-row" key={c.name}>
                <input
                  type="checkbox"
                  checked={current.includes(c.name)}
                  disabled={current.includes(c.name) && checkedCount <= 1}
                  onChange={() => toggle(c.name)}
                />
                <span>{c.name}</span>
                <span className="schema-type">{c.type}</span>
              </label>
            ))}
          </div>
          <button className="small" onClick={() => onColumns(null)} disabled={isAll}>
            {t("inspector.allColumns")}
          </button>
        </>
      ) : isTable ? (
        <div className="muted small">{t("inspector.sourceSchemaUnavailable")}</div>
      ) : (
        <div className="muted small">{t("inspector.modelPortNoColumns")}</div>
      )}
    </div>
  );
}

export default function Inspector({
  selectedNode,
  selectedEdge,
  nodes,
  validation,
  connections,
  models,
  datasets,
  datasetsLoading,
  datasetsError,
  running,
  onParam,
  onToggleDraft,
  onRunToNode,
  onRefreshCheckpoint,
  onDeleteNode,
  onUpdateEdge,
  onDeleteEdge,
}: {
  selectedNode: any;
  selectedEdge: any;
  nodes: any[];
  validation: Validation | null;
  connections: DbConnection[];
  models: SavedModel[];
  datasets: DatasetInfo[];
  datasetsLoading: boolean;
  datasetsError: string;
  running: boolean;
  onParam: (key: string, value: any) => void;
  onToggleDraft: (nodeId: string) => void;
  onRunToNode: (nodeId: string) => void;
  onRefreshCheckpoint: (nodeId: string) => void;
  onDeleteNode: (nodeId: string) => void;
  onUpdateEdge: (edge: any, patch: Record<string, any>) => void;
  onDeleteEdge: (edgeId: string) => void;
}) {
  const { t } = useI18n();
  const selectedDef: BlockDef | undefined = selectedNode?.data?.def;
  return (
    <aside className="inspector">
      {selectedNode && selectedDef ? (
        <NodeInspector
          node={selectedNode}
          def={selectedDef}
          validation={validation}
          connections={connections}
          models={models}
          datasets={datasets}
          datasetsLoading={datasetsLoading}
          datasetsError={datasetsError}
          onParam={onParam}
          onToggleDraft={() => onToggleDraft(selectedNode.id)}
          onRunToNode={() => onRunToNode(selectedNode.id)}
          onRefreshCheckpoint={() => onRefreshCheckpoint(selectedNode.id)}
          onDelete={() => onDeleteNode(selectedNode.id)}
          running={running}
        />
      ) : selectedEdge ? (
        <EdgeInspector
          edge={selectedEdge}
          nodes={nodes}
          validation={validation}
          onColumns={(cols) => onUpdateEdge(selectedEdge, { columns: cols })}
          onRows={(patch) => onUpdateEdge(selectedEdge, patch)}
          onDelete={() => onDeleteEdge(selectedEdge.id)}
        />
      ) : (
        <div className="inspector-empty">
          <div className="inspector-empty-icon"><Icon name="workflow" size={24} /></div>
          <h3>{t("inspector.title")}</h3>
          <p className="muted">{t("inspector.emptyText")}</p>
          <div className="hint-list">
            <div><span>1</span> {t("inspector.step1")}</div>
            <div><span>2</span> {t("inspector.step2")}</div>
            <div><span>3</span> {t("inspector.step3")}</div>
          </div>
          <p className="muted small">
            {t("inspector.emptyHint")}
          </p>
        </div>
      )}

          <div className={`validation-box ${validation ? (validation.ok ? "ok" : "bad") : ""}`}>
            <div className="section-title">{t("inspector.graphValidation")}</div>
            {validation?.ok && (
              <div className="ok-text"><Icon name="check" size={15} /> {t("inspector.valid")}</div>
            )}
            {validation && !validation.ok && (
              <div className="error-list">
                {validation.errors.map((e, i) => (
                  <div className="error-item" key={i}>
                    <Icon name="alert" size={14} />
                    <span>
                      {e.message}
                      {e.node_id && <span className="muted"> · {e.node_id}</span>}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
    </aside>
  );
}
