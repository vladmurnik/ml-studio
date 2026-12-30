import { useMemo, type Dispatch, type SetStateAction } from "react";
import { BlockDef } from "../../api";
import { Icon } from "../ui";
import { categoryMeta } from "../../lib/graph";

export default function BlockPalette({
  blocks,
  onAddBlock,
  collapsedCats,
  setCollapsedCats,
  paletteSearch,
  setPaletteSearch,
}: {
  blocks: BlockDef[];
  onAddBlock: (def: BlockDef) => void;
  collapsedCats: Record<string, boolean>;
  setCollapsedCats: Dispatch<SetStateAction<Record<string, boolean>>>;
  paletteSearch: string;
  setPaletteSearch: Dispatch<SetStateAction<string>>;
}) {
  const paletteQuery = paletteSearch.trim().toLowerCase();
  const searching = paletteQuery.length > 0;
  const grouped = useMemo(() => {
    const g: Record<string, BlockDef[]> = {};
    for (const b of blocks) {
      if (searching) {
        const hay = `${b.label} ${b.description} ${b.category}`.toLowerCase();
        if (!hay.includes(paletteQuery)) continue;
      }
      (g[b.category] ||= []).push(b);
    }
    return g;
  }, [blocks, paletteQuery, searching]);

  return (
        <aside className="palette">
          <div className="palette-head">
            <div className="palette-title">Библиотека блоков</div>
            <span className="pill outline-pill">{blocks.length} блоков</span>
          </div>
          <div className="palette-subtitle">Нажмите на блок, чтобы добавить его на холст</div>

          <div className="palette-search">
            <Icon name="search" size={14} />
            <input
              type="search"
              value={paletteSearch}
              onChange={(e) => setPaletteSearch(e.target.value)}
              placeholder="Поиск блоков…"
              aria-label="Поиск блоков"
            />
          </div>
          {searching && Object.keys(grouped).length === 0 && (
            <div className="palette-empty muted">Ничего не найдено</div>
          )}
          {Object.entries(grouped).map(([category, list]) => {
            const collapsed = !searching && !!collapsedCats[category];
            const cat = categoryMeta(category);
            return (
              <section className={`palette-group cat-${cat.key} ${collapsed ? "collapsed" : ""}`} key={category}>
                <button
                  type="button"
                  className="palette-cat"
                  aria-expanded={!collapsed}
                  onClick={() => {
                    if (!searching) {
                      setCollapsedCats((prev) => ({ ...prev, [category]: !prev[category] }));
                    }
                  }}
                >
                  <span className="palette-cat-icon"><Icon name={cat.icon} size={13} /></span>
                  <span className="palette-cat-label">{category}</span>
                  <span className="palette-count">{list.length}</span>
                  <span className="palette-caret">{collapsed ? "▸" : "▾"}</span>
                </button>
                {!collapsed && (
                  <div className="palette-list">
                    {list.map((b) => (
                      <button className="palette-item" key={b.type} title={b.description} onClick={() => onAddBlock(b)}>
                        <span>{b.label}</span>
                        <span className="palette-plus"><Icon name="plus" size={13} /></span>
                      </button>
                    ))}
                  </div>
                )}
              </section>
            );
          })}
        </aside>

  );
}
