"""Reviewed candidate calculation. It requires exactly one development segment."""
from model import evaluate, fit, validate_bars


def score(development, config, window):
    train_end = config["train_bars"]
    validation_end = train_end + config["validation_bars"]
    if len(development) != validation_end:
        raise ValueError("candidate must receive exactly the development segment")
    validate_bars(development, 0)
    threshold = fit(development[:train_end], window)
    train, *_ = evaluate(development, 0, train_end, window, threshold, config)
    validation, *_ = evaluate(development, train_end + config["embargo_bars"],
                              validation_end, window, threshold, config)
    return {"window": window, "threshold": threshold, "train": train, "validation": validation}
