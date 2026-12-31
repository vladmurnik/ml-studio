import type { Graph } from "../api";

export type ProjectTemplateId = "blank" | "classification" | "regression" | "cross_validate" | "tune";

export type ProjectTemplate = {
  id: ProjectTemplateId;
  graph: Graph;
};

const EDGE_BASE = {
  columns: null,
  rows_mode: "all",
  row_limit: null,
  row_offset: 0,
  row_filter: "",
} as const;

function chainGraph(
  nodes: Graph["nodes"],
  edges: Array<{ id: string; source: string; sourceHandle: string; target: string; targetHandle: string }>
): Graph {
  return {
    nodes,
    edges: edges.map((edge) => ({ ...EDGE_BASE, ...edge })),
  };
}

const classificationGraph = chainGraph(
  [
    { id: "file_source_1", type: "file_source", params: { dataset_id: "" }, position: { x: 20, y: 40 } },
    {
      id: "split_1",
      type: "split",
      params: { test_percent: 25, seed: 42, stratify: "" },
      position: { x: 300, y: 40 },
    },
    {
      id: "train_1",
      type: "train",
      params: {
        model_type: "random_forest_classifier",
        target: "",
        features: "",
        hyperparams: "{}",
        seed: 42,
      },
      position: { x: 580, y: 20 },
    },
    {
      id: "evaluate_1",
      type: "evaluate",
      params: { prediction_column: "prediction" },
      position: { x: 860, y: 150 },
    },
  ],
  [
    { id: "e1", source: "file_source_1", sourceHandle: "out", target: "split_1", targetHandle: "in" },
    { id: "e2", source: "split_1", sourceHandle: "train", target: "train_1", targetHandle: "train" },
    { id: "e3", source: "train_1", sourceHandle: "model", target: "evaluate_1", targetHandle: "model" },
    { id: "e4", source: "split_1", sourceHandle: "test", target: "evaluate_1", targetHandle: "data" },
  ]
);

const regressionGraph = chainGraph(
  [
    { id: "file_source_1", type: "file_source", params: { dataset_id: "" }, position: { x: 20, y: 40 } },
    {
      id: "split_1",
      type: "split",
      params: { test_percent: 25, seed: 42, stratify: "" },
      position: { x: 300, y: 40 },
    },
    {
      id: "train_1",
      type: "train",
      params: {
        model_type: "linear_regression",
        target: "",
        features: "",
        hyperparams: "{}",
        seed: 42,
      },
      position: { x: 580, y: 20 },
    },
    {
      id: "evaluate_1",
      type: "evaluate",
      params: { prediction_column: "prediction" },
      position: { x: 860, y: 150 },
    },
  ],
  [
    { id: "e1", source: "file_source_1", sourceHandle: "out", target: "split_1", targetHandle: "in" },
    { id: "e2", source: "split_1", sourceHandle: "train", target: "train_1", targetHandle: "train" },
    { id: "e3", source: "train_1", sourceHandle: "model", target: "evaluate_1", targetHandle: "model" },
    { id: "e4", source: "split_1", sourceHandle: "test", target: "evaluate_1", targetHandle: "data" },
  ]
);

const crossValidateGraph = chainGraph(
  [
    { id: "file_source_1", type: "file_source", params: { dataset_id: "" }, position: { x: 20, y: 40 } },
    {
      id: "cv_1",
      type: "cross_validate",
      params: {
        model_type: "random_forest_classifier",
        target: "",
        features: "",
        hyperparams: "{}",
        cv: 5,
        seed: 42,
      },
      position: { x: 320, y: 40 },
    },
  ],
  [{ id: "e1", source: "file_source_1", sourceHandle: "out", target: "cv_1", targetHandle: "train" }]
);

const tuneGraph = chainGraph(
  [
    { id: "file_source_1", type: "file_source", params: { dataset_id: "" }, position: { x: 20, y: 40 } },
    {
      id: "split_1",
      type: "split",
      params: { test_percent: 25, seed: 42, stratify: "" },
      position: { x: 290, y: 40 },
    },
    {
      id: "tune_1",
      type: "tune_model",
      params: {
        method: "grid",
        model_type: "random_forest_classifier",
        target: "",
        features: "",
        hyperparams: "{}",
        param_grid: "{}",
        cv: 5,
        n_iter: 10,
        scoring: "auto",
        max_seconds: 0,
        seed: 42,
      },
      position: { x: 560, y: 20 },
    },
    {
      id: "evaluate_1",
      type: "evaluate",
      params: { prediction_column: "prediction" },
      position: { x: 840, y: 150 },
    },
  ],
  [
    { id: "e1", source: "file_source_1", sourceHandle: "out", target: "split_1", targetHandle: "in" },
    { id: "e2", source: "split_1", sourceHandle: "train", target: "tune_1", targetHandle: "train" },
    { id: "e3", source: "tune_1", sourceHandle: "model", target: "evaluate_1", targetHandle: "model" },
    { id: "e4", source: "split_1", sourceHandle: "test", target: "evaluate_1", targetHandle: "data" },
  ]
);

export const PROJECT_TEMPLATES: ProjectTemplate[] = [
  { id: "blank", graph: { nodes: [], edges: [] } },
  { id: "classification", graph: classificationGraph },
  { id: "regression", graph: regressionGraph },
  { id: "cross_validate", graph: crossValidateGraph },
  { id: "tune", graph: tuneGraph },
];
