"""Supervised link prediction: logistic regression with structural features.

CHRONOLOGICAL protocol (no temporal leakage): the model is trained on an EARLIER
cut whose emergence outcome is already observed, then applied to a LATER cut. The
three preliminary cuts (2017/2019/2021) are not an automatic train/val/test split;
here we train on cut T_i and test on cut T_{i+1}. Class imbalance is handled only in
training (``class_weight='balanced'``); the test prevalence is left untouched.
"""

from __future__ import annotations

import numpy as np


def train_logreg(X: np.ndarray, y: np.ndarray, *, seed: int = 0, balance=True, weights=None):
    """Fit a standardized logistic regression (balanced classes) on training pairs."""
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    model = make_pipeline(
        StandardScaler(),
        LogisticRegression(class_weight="balanced" if balance else None, max_iter=2000, random_state=seed),
    )
    fit_options = {}
    if weights is not None:
        fit_options = {"standardscaler__sample_weight": weights,
                       "logisticregression__sample_weight": weights}
    model.fit(X, y, **fit_options)
    return model


def score_logreg(model, X: np.ndarray) -> list[float]:
    """Return P(emergent) for each test pair."""
    if len(X) == 0:
        return []
    return list(model.predict_proba(X)[:, 1])
