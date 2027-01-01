from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
from sklearn.inspection import permutation_importance
from sklearn.metrics import (
    accuracy_score,
    auc,
    confusion_matrix,
    f1_score,
    mean_absolute_error,
    mean_squared_error,
    precision_recall_curve,
    precision_recall_fscore_support,
    precision_score,
    r2_score,
    recall_score,
    roc_auc_score,
    roc_curve,
)

REPORT_VERSION = 1
MAX_CURVE_POINTS = 100
MAX_REGRESSION_POINTS = 300
PERMUTATION_REPEATS = 5


def _py_scalar(value: Any) -> Any:
    if isinstance(value, np.generic):
        return value.item()
    if hasattr(value, "item") and not isinstance(value, (str, bytes, dict, list, tuple)):
        try:
            return value.item()
        except Exception:
            pass
    return value


def _finite_float(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _non_null(value: Any) -> float:
    result = _finite_float(value)
    return 0.0 if result is None else result


def _as_1d(values: Any) -> np.ndarray:
    if isinstance(values, (pd.Series, pd.Index)):
        arr = values.to_numpy()
    elif isinstance(values, np.ndarray):
        arr = values
    else:
        arr = np.asarray(list(values) if not isinstance(values, (str, bytes)) else [values])
    return np.asarray(arr).ravel()


def _valid_mask(y_true: np.ndarray, y_pred: np.ndarray) -> np.ndarray:
    if len(y_true) == 0:
        return np.zeros(0, dtype=bool)
    true_na = pd.isna(pd.Series(y_true)).to_numpy()
    pred_na = pd.isna(pd.Series(y_pred)).to_numpy()
    return ~(true_na | pred_na)


def _subset_rows(obj: Any, mask: np.ndarray, expected_len: int) -> Any:
    if obj is None or bool(mask.all()):
        return obj
    if hasattr(obj, "iloc") and len(obj) == expected_len:
        return obj.iloc[mask]
    if isinstance(obj, np.ndarray) and obj.ndim >= 1 and obj.shape[0] == expected_len:
        return obj[mask]
    if isinstance(obj, (list, tuple)) and len(obj) == expected_len:
        return np.asarray(obj)[mask]
    return obj


def _downsample(items: list[Any], limit: int) -> list[Any]:
    count = len(items)
    if count <= limit:
        return list(items)
    if limit <= 1:
        return [items[0]]
    indices = [int(round(i * (count - 1) / (limit - 1))) for i in range(limit)]
    return [items[i] for i in indices]


def _infer_classes(y_true: np.ndarray, y_pred: np.ndarray) -> list[Any]:
    values: list[Any] = []
    for arr in (y_true, y_pred):
        for raw in arr:
            value = _py_scalar(raw)
            if value not in values:
                values.append(value)
    try:
        return sorted(values)
    except TypeError:
        return sorted(values, key=lambda item: (type(item).__name__, str(item)))


def _normalize_json_value(value: Any) -> Any:
    value = _py_scalar(value)
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, np.ndarray):
        return [_normalize_json_value(item) for item in value.tolist()]
    if isinstance(value, dict):
        return {str(k): _normalize_json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize_json_value(item) for item in value]
    return value


def _normalize_feature_importance(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, (list, tuple)):
        return []
    result: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        feature = item.get("feature")
        if feature is None:
            continue
        result.append(
            {
                "feature": str(_py_scalar(feature)),
                "importance": _finite_float(item.get("importance")),
            }
        )
    result.sort(
        key=lambda entry: (
            entry["importance"] is None,
            -(entry["importance"] if entry["importance"] is not None else 0.0),
            entry["feature"],
        )
    )
    return result


def _feature_importance(
    native: Any,
    estimator: Any,
    X: Any,
    y: np.ndarray,
    feature_names: list[str] | None,
) -> list[dict[str, Any]]:
    normalized = _normalize_feature_importance(native)
    if normalized:
        return normalized
    if estimator is None or X is None:
        return []
    try:
        result = permutation_importance(
            estimator,
            X,
            y,
            n_repeats=PERMUTATION_REPEATS,
            random_state=0,
        )
        values = np.asarray(result.importances_mean, dtype=float)
    except Exception:
        return []
    if hasattr(X, "columns"):
        names = [str(column) for column in X.columns]
    elif feature_names is not None:
        names = [str(name) for name in feature_names]
    elif hasattr(estimator, "feature_names_in_"):
        names = [str(name) for name in estimator.feature_names_in_]
    else:
        names = [f"feature_{idx}" for idx in range(len(values))]
    if len(names) != len(values):
        return []
    entries = [
        {"feature": name, "importance": _finite_float(value)}
        for name, value in zip(names, values)
    ]
    return _normalize_feature_importance(entries)


def _binary_curve_data(
    y_binary: np.ndarray, scores: Any
) -> tuple[float | None, list[list[float]], float | None, list[list[float]]] | None:
    y_bin = np.asarray(y_binary, dtype=bool).ravel()
    try:
        score_arr = np.asarray(scores, dtype=float).ravel()
    except (TypeError, ValueError):
        return None
    if len(score_arr) != len(y_bin):
        return None
    mask = np.isfinite(score_arr)
    if not bool(mask.all()):
        y_bin = y_bin[mask]
        score_arr = score_arr[mask]
    if y_bin.size < 2 or np.unique(y_bin).size < 2:
        return None
    try:
        fpr, tpr, _ = roc_curve(y_bin, score_arr)
        roc_auc = _finite_float(auc(fpr, tpr))
        precision, recall, _ = precision_recall_curve(y_bin, score_arr)
        pr_auc = _finite_float(auc(recall, precision))
    except Exception:
        return None
    roc_points = _downsample(
        [[float(x), float(y)] for x, y in zip(fpr, tpr)], MAX_CURVE_POINTS
    )
    # Recall from precision_recall_curve is descending; reverse for plotting order.
    pr_points = _downsample(
        [[float(r), float(p)] for r, p in zip(recall[::-1], precision[::-1])],
        MAX_CURVE_POINTS,
    )
    return roc_auc, roc_points, pr_auc, pr_points


def _classification_curves(
    y_true: np.ndarray, class_values: list[Any], proba: Any
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], float | None]:
    if proba is None or not class_values or len(y_true) == 0:
        return [], [], None
    if len(pd.unique(pd.Series(y_true))) < 2:
        return [], [], None
    try:
        arr = np.asarray(proba, dtype=float)
    except (TypeError, ValueError):
        return [], [], None
    n_classes = len(class_values)
    if arr.ndim == 1:
        if n_classes != 2 or arr.shape[0] != len(y_true):
            return [], [], None
        data = _binary_curve_data(y_true == class_values[1], arr)
        if data is None:
            return [], [], None
        roc_auc, roc_points, pr_auc, pr_points = data
        label = str(class_values[1])
        return (
            [{"label": label, "auc": roc_auc, "points": roc_points}],
            [{"label": label, "auc": pr_auc, "points": pr_points}],
            roc_auc,
        )
    if arr.ndim != 2 or arr.shape[0] != len(y_true) or arr.shape[1] != n_classes:
        return [], [], None
    if n_classes == 2:
        data = _binary_curve_data(y_true == class_values[1], arr[:, 1])
        if data is None:
            return [], [], None
        roc_auc, roc_points, pr_auc, pr_points = data
        label = str(class_values[1])
        return (
            [{"label": label, "auc": roc_auc, "points": roc_points}],
            [{"label": label, "auc": pr_auc, "points": pr_points}],
            roc_auc,
        )
    roc_curves: list[dict[str, Any]] = []
    pr_curves: list[dict[str, Any]] = []
    class_aucs: list[float] = []
    all_valid = True
    for idx, class_value in enumerate(class_values):
        label = str(class_value)
        y_bin = y_true == class_value
        data = None
        if np.unique(y_bin).size >= 2:
            data = _binary_curve_data(y_bin, arr[:, idx])
        if data is None:
            all_valid = False
            roc_curves.append({"label": label, "auc": None, "points": []})
            pr_curves.append({"label": label, "auc": None, "points": []})
            continue
        roc_auc, roc_points, pr_auc, pr_points = data
        if roc_auc is None:
            all_valid = False
        else:
            class_aucs.append(roc_auc)
        roc_curves.append({"label": label, "auc": roc_auc, "points": roc_points})
        pr_curves.append({"label": label, "auc": pr_auc, "points": pr_points})
    macro_auc = (
        _finite_float(float(np.mean(class_aucs))) if all_valid and class_aucs else None
    )
    return roc_curves, pr_curves, macro_auc


def _classification_report(
    y_true: np.ndarray,
    y_pred: np.ndarray,
    proba: Any,
    classes: Any,
) -> tuple[dict[str, Any], list[str], dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    class_list = list(classes) if classes is not None else []
    if class_list:
        class_values = [_py_scalar(value) for value in class_list]
    else:
        class_values = _infer_classes(y_true, y_pred)
    labels = [str(value) for value in class_values]
    count = len(y_true)
    if count == 0 or not class_values:
        metrics = {
            "accuracy": None,
            "precision": None,
            "recall": None,
            "f1": None,
            "roc_auc": None,
        }
        confusion = {"labels": labels, "matrix": []}
        return metrics, labels, confusion, [], [], []

    try:
        accuracy = _finite_float(accuracy_score(y_true, y_pred))
    except Exception:
        accuracy = None
    try:
        precision = _finite_float(
            precision_score(
                y_true, y_pred, labels=class_values, average="weighted", zero_division=0
            )
        )
    except Exception:
        precision = None
    try:
        recall = _finite_float(
            recall_score(
                y_true, y_pred, labels=class_values, average="weighted", zero_division=0
            )
        )
    except Exception:
        recall = None
    try:
        f1 = _finite_float(
            f1_score(
                y_true, y_pred, labels=class_values, average="weighted", zero_division=0
            )
        )
    except Exception:
        f1 = None

    try:
        matrix = confusion_matrix(y_true, y_pred, labels=class_values)
        matrix_rows = [[int(value) for value in row] for row in matrix.tolist()]
        confusion = {"labels": labels, "matrix": matrix_rows}
    except Exception:
        confusion = {"labels": labels, "matrix": []}

    try:
        prec_values, rec_values, f1_values, support_values = (
            precision_recall_fscore_support(
                y_true,
                y_pred,
                labels=class_values,
                average=None,
                zero_division=0,
            )
        )
        per_class = [
            {
                "label": labels[idx],
                "precision": _non_null(prec_values[idx]),
                "recall": _non_null(rec_values[idx]),
                "f1": _non_null(f1_values[idx]),
                "support": int(support_values[idx]),
            }
            for idx in range(len(class_values))
        ]
    except Exception:
        per_class = []

    roc_curves, pr_curves, roc_auc = _classification_curves(
        y_true, class_values, proba
    )
    metrics = {
        "accuracy": accuracy,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "roc_auc": roc_auc,
    }
    return metrics, labels, confusion, per_class, roc_curves, pr_curves


def _regression_points(
    actual: np.ndarray, predicted: np.ndarray
) -> list[dict[str, float]]:
    points: list[dict[str, float]] = []
    for true_value, pred_value in zip(actual, predicted):
        actual_float = _finite_float(true_value)
        pred_float = _finite_float(pred_value)
        if actual_float is None or pred_float is None:
            continue
        residual = _finite_float(actual_float - pred_float)
        if residual is None:
            continue
        points.append(
            {
                "actual": actual_float,
                "predicted": pred_float,
                "residual": residual,
            }
        )
    if len(points) > MAX_REGRESSION_POINTS:
        points = _downsample(points, MAX_REGRESSION_POINTS)
    return points


def build_report(
    task: str,
    y_true: Any,
    y_pred: Any,
    *,
    proba: Any = None,
    classes: Any = None,
    feature_importance: Any = None,
    estimator: Any = None,
    X: Any = None,
    feature_names: list[str] | None = None,
) -> dict[str, Any]:
    """Build a strict JSON-serializable model evaluation report."""
    task_name = str(task or "").strip().lower()
    if task_name not in ("classification", "regression"):
        raise ValueError(f"Unsupported task: {task!r}")
    y_true_arr = _as_1d(y_true)
    y_pred_arr = _as_1d(y_pred)
    if len(y_true_arr) != len(y_pred_arr):
        raise ValueError("y_true and y_pred must have the same length")
    original_count = len(y_true_arr)
    valid = _valid_mask(y_true_arr, y_pred_arr)
    filtered = bool(valid.size and not bool(valid.all()))
    if filtered:
        y_true_arr = y_true_arr[valid]
        y_pred_arr = y_pred_arr[valid]
    X_filtered = _subset_rows(X, valid, original_count) if filtered else X

    if task_name == "classification":
        proba_arr = proba
        if proba is not None:
            try:
                proba_arr = np.asarray(proba)
            except Exception:
                proba_arr = None
            if proba_arr is not None and filtered and proba_arr.ndim >= 1 and proba_arr.shape[0] == original_count:
                proba_arr = proba_arr[valid]
        metrics, labels, confusion, per_class, roc_curves, pr_curves = (
            _classification_report(y_true_arr, y_pred_arr, proba_arr, classes)
        )
        importance = _feature_importance(
            feature_importance, estimator, X_filtered, y_true_arr, feature_names
        )
        report = {
            "version": REPORT_VERSION,
            "task": "classification",
            "n_samples": int(len(y_true_arr)),
            "metrics": metrics,
            "classes": labels,
            "confusion_matrix": confusion,
            "per_class": per_class,
            "roc_curves": roc_curves,
            "pr_curves": pr_curves,
            "regression": None,
            "feature_importance": importance,
        }
        return _normalize_json_value(report)

    true_numeric = pd.to_numeric(pd.Series(y_true_arr), errors="coerce").to_numpy(dtype=float)
    pred_numeric = pd.to_numeric(pd.Series(y_pred_arr), errors="coerce").to_numpy(dtype=float)
    finite = np.isfinite(true_numeric) & np.isfinite(pred_numeric)
    if not bool(finite.all()):
        current_len = len(y_true_arr)
        true_numeric = true_numeric[finite]
        pred_numeric = pred_numeric[finite]
        y_true_arr = y_true_arr[finite]
        X_filtered = (
            _subset_rows(X_filtered, finite, current_len) if X_filtered is not None else None
        )
    if len(true_numeric) == 0:
        metrics = {"mae": None, "rmse": None, "r2": None}
        points: list[dict[str, float]] = []
    else:
        mae = _finite_float(mean_absolute_error(true_numeric, pred_numeric))
        try:
            rmse = _finite_float(mean_squared_error(true_numeric, pred_numeric) ** 0.5)
        except Exception:
            rmse = None
        try:
            r2 = _finite_float(r2_score(true_numeric, pred_numeric))
        except Exception:
            r2 = None
        metrics = {"mae": mae, "rmse": rmse, "r2": r2}
        points = _regression_points(true_numeric, pred_numeric)
    importance = _feature_importance(
        feature_importance, estimator, X_filtered, y_true_arr, feature_names
    )
    report = {
        "version": REPORT_VERSION,
        "task": "regression",
        "n_samples": int(len(true_numeric)),
        "metrics": metrics,
        "classes": [],
        "confusion_matrix": None,
        "per_class": [],
        "roc_curves": [],
        "pr_curves": [],
        "regression": {"points": points},
        "feature_importance": importance,
    }
    return _normalize_json_value(report)
