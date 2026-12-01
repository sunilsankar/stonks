"""
Self-check for screener completed-bar handling.
"""

import pandas as pd

from screener import _drop_partial_bar


def test_drop_partial_bar():
    today = pd.Timestamp.now().normalize()
    yesterday = today - pd.Timedelta(days=1)
    df = pd.DataFrame(
        {"Close": [1.0, 2.0, 3.0], "Volume": [100, 200, 300]},
        index=pd.DatetimeIndex(
            [
                yesterday - pd.Timedelta(days=2),
                yesterday,
                today,
            ]
        ),
    )

    dropped = _drop_partial_bar(df)
    assert len(dropped) == 2, f"Expected partial bar dropped, got {len(dropped)}"
    assert dropped.index[-1].normalize() == yesterday, "Last row should be yesterday"

    complete = df.iloc[:-1]
    assert len(_drop_partial_bar(complete)) == 2, "Completed bars must be kept"

    empty = _drop_partial_bar(df.iloc[:0])
    assert empty.empty, "Empty frame must stay empty"
    print("✓ completed-bar handling passed")


if __name__ == "__main__":
    test_drop_partial_bar()
    print("ALL SCREENER CHECKS PASSED")
