import { useEffect, useRef, useState } from "react";
import { BlockDef, Connection as DbConnection, FieldDef, SavedModel, Schema, Validation } from "../../api";
import { Icon } from "../ui";
import { categoryMeta, edgeRowsOf } from "../../lib/graph";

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
        <span className="muted">Модель:</span> {schema.model_type} ({schema.task})
      </div>
      <div>
        <span className="muted">Target:</span> {schema.target}
      </div>
      <div>
        <span className="muted">Признаки:</span> {schema.features.join(", ")}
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
  onParam: (key: string, value: any) => void;
  onToggleDraft: () => void;
  onRunToNode: () => void;
  onRefreshCheckpoint: () => void;
  onDelete: () => void;
  running: boolean;
}) {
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
            <h3>{def.label}</h3>
            <p className="muted small">{def.description}</p>
          </div>
        </div>
        <button
          type="button"
          className="ghost small inspector-delete"
          title="Удалить выбранный блок (Delete)"
          onClick={onDelete}
          disabled={running}
        >
          <Icon name="trash" size={14} />
          Удалить
        </button>
      </div>
      <div className="node-id muted small">ID · {node.id}</div>
      {node.data.draft ? (
        <div className="box draft-box">
          <div><strong>Черновик.</strong> Блок хранится на холсте, но не проверяется, не участвует в запуске и не попадает в экспорт.</div>
          <button type="button" className="small primary" onClick={onToggleDraft} disabled={running}>
            Включить в запуск
          </button>
        </div>
      ) : (
        <button type="button" className="ghost small draft-toggle" onClick={onToggleDraft} disabled={running}>
          Перевести в черновики
        </button>
      )}
      {!node.data.draft && node.data.error && <div className="box error">{node.data.error}</div>}
      {!node.data.draft && node.data.stale && (
        <div className="box warn">Контрольная точка устарела: вход изменился, но пока используется закреплённый снимок.</div>
      )}

      <div className="section-title">Параметры</div>
      {def.fields.length === 0 && <div className="muted small">У блока нет параметров.</div>}
      {def.fields.map((f) => (
        <FieldInput
          key={`${node.id}:${f.key}`}
          field={f}
          value={node.data.params[f.key]}
          connections={connections}
          models={models}
          onChange={(v) => onParam(f.key, v)}
        />
      ))}

      {!node.data.draft && (
        <div className="run-to-node">
          <button className="primary small" onClick={onRunToNode} disabled={running}>
            Запустить до этого узла
          </button>
          {def.type === "checkpoint" && (
            <button className="small" onClick={onRefreshCheckpoint} disabled={running}>
              Пересчитать контрольную точку
            </button>
          )}
        </div>
      )}
      <div className="muted small">Блок также можно удалить клавишей Delete или Backspace на холсте.</div>

      <div className="section-title">Выходные схемы</div>
      {def.outputs.map((p) => (
        <div className="schema-block" key={p.name}>
          <div className="schema-port">{p.label}</div>
          {schemaByPort[p.name] ? schemaSummary(schemaByPort[p.name]) : <div className="muted small">Нет схемы</div>}
        </div>
      ))}
    </div>
  );
}

function FieldInput({
  field,
  value,
  connections,
  models,
  onChange,
}: {
  field: FieldDef;
  value: any;
  connections: DbConnection[];
  models: SavedModel[];
  onChange: (v: any) => void;
}) {
  return (
    <label className="field">
      <span className="field-label">{field.label}</span>
      {field.type === "textarea" || field.type === "json" ? (
        <textarea
          className={field.type === "json" ? "mono" : ""}
          rows={field.type === "json" ? 3 : 4}
          value={value ?? ""}
          placeholder={field.placeholder}
          onChange={(e) => onChange(e.target.value)}
        />
      ) : field.type === "select" ? (
        <select value={value ?? ""} onChange={(e) => onChange(e.target.value)}>
          {(field.options || []).map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      ) : field.type === "connection" ? (
        <select value={value ?? ""} onChange={(e) => onChange(e.target.value)}>
          <option value="">— выберите подключение —</option>
          {connections.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name} ({c.kind})
            </option>
          ))}
        </select>
      ) : field.type === "model" ? (
        <select value={value ?? ""} onChange={(e) => onChange(e.target.value)}>
          <option value="">— выберите модель —</option>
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
                {o.label}
              </button>
            );
          })}
        </div>
      ) : field.type === "number" ? (
        <NumberField value={value} placeholder={field.placeholder} onChange={onChange} />
      ) : (
        <input
          type="text"
          value={value ?? ""}
          placeholder={field.placeholder}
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
          <h3>Связь</h3>
          <p className="muted small">
            {srcNode?.data?.def?.label || edge.source} → {dstNode?.data?.def?.label || edge.target}
          </p>
        </div>
        <button
          type="button"
          className="danger small inspector-delete"
          title="Удалить выбранную связь (Delete)"
          onClick={onDelete}
        >
          Удалить связь
        </button>
      </div>
      <div className="muted small">
        {edge.sourceHandle} → {edge.targetHandle}
      </div>
      <div className="hint-row">
        <span>Удалить связь можно двойным нажатием по ней на холсте или клавишей Delete.</span>
      </div>
      {edge.data?.error && <div className="box error">{edge.data.error}</div>}
      {isTable && (
        <>
          <div className="section-title">Строки, которые идут дальше</div>
          <div className="form-grid edge-rows-grid">
            <label className="field">
              <span className="field-label">Режим выбора строк</span>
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
                <option value="all">Все строки</option>
                <option value="first">Первые N строк</option>
                <option value="range">Диапазон: N строк со смещением</option>
                <option value="filter">Фильтр SQL-условием</option>
              </select>
            </label>
            {(rows.rows_mode === "first" || rows.rows_mode === "range") && (
              <label className="field">
                <span className="field-label">Сколько строк</span>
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
                <span className="field-label">Смещение (пропустить строк)</span>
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
                <span className="field-label">SQL-условие WHERE (DuckDB)</span>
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
              Можно использовать функции DuckDB: <code>amount &gt; 100</code>, <code>lower(region) = 'north'</code>, <code>amount BETWEEN 10 AND 50</code>.
            </div>
          )}
        </>
      )}
      <div className="section-title">Колонки, которые идут дальше</div>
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
            Все колонки
          </button>
        </>
      ) : isTable ? (
        <div className="muted small">Схема источника пока недоступна: исправьте ошибки в блоке-источнике.</div>
      ) : (
        <div className="muted small">Для порта модели выбор колонок не применяется.</div>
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
  running: boolean;
  onParam: (key: string, value: any) => void;
  onToggleDraft: (nodeId: string) => void;
  onRunToNode: (nodeId: string) => void;
  onRefreshCheckpoint: (nodeId: string) => void;
  onDeleteNode: (nodeId: string) => void;
  onUpdateEdge: (edge: any, patch: Record<string, any>) => void;
  onDeleteEdge: (edgeId: string) => void;
}) {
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
          <h3>Инспектор</h3>
          <p className="muted">Выберите блок или связь на холсте, чтобы настроить параметры.</p>
          <div className="hint-list">
            <div><span>1</span> Выберите блок</div>
            <div><span>2</span> Настройте параметры или колонки на связи</div>
            <div><span>3</span> Запустите граф и смотрите метрики</div>
          </div>
          <p className="muted small">
            Соединяйте блоки за порты. Удалить блок можно крестиком, кнопкой в инспекторе или клавишей Delete.
          </p>
        </div>
      )}

          <div className={`validation-box ${validation ? (validation.ok ? "ok" : "bad") : ""}`}>
            <div className="section-title">Проверка графа</div>
            {validation?.ok && (
              <div className="ok-text"><Icon name="check" size={15} /> Граф валиден</div>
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
