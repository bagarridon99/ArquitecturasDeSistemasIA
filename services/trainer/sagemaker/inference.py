"""SageMaker inference handlers for the Serverless endpoint (built-in XGBoost container).

Input: text/csv, one transaction per line with 29 values (V1..V28, Amount). Output: fraud probability per line.
"""
import os
import pickle

import numpy as np
import xgboost as xgb

FEATURES = [f"V{i}" for i in range(1, 29)] + ["Amount"]


def model_fn(model_dir):
    with open(os.path.join(model_dir, "xgboost-model"), "rb") as fh:
        return pickle.load(fh)


def input_fn(body, content_type):
    if content_type != "text/csv":
        raise ValueError(f"unsupported content type {content_type}")
    text = body.decode() if isinstance(body, (bytes, bytearray)) else body
    rows = [[float(v) for v in line.split(",")] for line in text.strip().splitlines()]
    return xgb.DMatrix(np.array(rows), feature_names=FEATURES)


def predict_fn(data, model):
    return model.predict(data)


def output_fn(prediction, accept):
    return ",".join(f"{p:.6f}" for p in prediction), "text/csv"
