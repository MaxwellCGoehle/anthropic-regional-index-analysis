"""
Build regressors and fit the baseline and simple models, with robustness checks
"""

from pathlib import Path
import numpy as np
import pandas as pd

import statsmodels.api as sm
from sklearn.linear_model import LinearRegression
from sklearn.metrics import r2_score, mean_absolute_error
from sklearn.model_selection import KFold, cross_val_predict
from itertools import combinations
import matplotlib.pyplot as plt

data_path = Path(__file__).resolve().parent.parent / "data"
technical_groups = ["Computer and Mathematical", "Life, Physical, and Social Science", "Production"]

v6_path = list(data_path.rglob("aei_claude_ai_2026-06-26.csv"))[0]
v6 = pd.read_csv(v6_path, low_memory=False)

v6_countries = v6[v6["geo_level"] == "country"]
country_data = pd.read_csv(data_path / "country_panel.csv", index_col="geo_id")

# 24 countries used for H1/v3 checks
basket_countries = pd.read_csv(data_path / "basket_shares.csv", index_col="geo_id").index.unique()


# one month of country data: non-technical share, number of occupation groups, usage
def get_month_data(month):
    month_rows = v6_countries[v6_countries["date_start"] == month]

    v6_occupations = month_rows[(month_rows["category_name"] == "soc_occupation") & (month_rows["hierarchy_level"] == 1) & (month_rows["metric_id"] == "pct")]
    v6_shares = v6_occupations.pivot(index="geo_id", columns="node_name", values="value")
    v6_total = v6_shares.sum(axis=1)
    non_tech_share = (v6_total - v6_shares[technical_groups].sum(axis=1)) / v6_total * 100
    groups = v6_shares.notna().sum(axis=1)

    usage = month_rows[(month_rows["category_name"] == "overall") & (month_rows["metric_id"] == "usage_per_capita_index")]
    usage = usage.set_index("geo_id")["value"]

    return pd.DataFrame({
        "non_tech_share": non_tech_share,
        "groups": groups,
        "usage": usage,
    })


def build_model_data(month_data):
    usage_vs_developers = pd.DataFrame({
        "usage": month_data["usage"],
        "developers": country_data["developers_per_100k"],
    }).dropna()
    usage_vs_developers = usage_vs_developers[(usage_vs_developers > 0).all(axis=1)]

    log_usage = np.log(usage_vs_developers["usage"])
    log_developers = np.log(usage_vs_developers["developers"])
    slope, intercept = np.polyfit(log_developers, log_usage, 1)
    beyond_developers = log_usage - (intercept + slope * log_developers)

    return pd.DataFrame({
        "non_tech_share": month_data["non_tech_share"],
        "beyond_developers": beyond_developers,
        "services": country_data["services_employment_pct"],
        "log_gdp": np.log(country_data["gdp_per_capita"]),
        "groups": month_data["groups"],
    }).dropna()


def fit_model(run_data, predictors):
    X = run_data[predictors]
    y = run_data["non_tech_share"]

    # OLS with HC3 SEs, used for the coefs and p-values
    model = sm.OLS(y, sm.add_constant(X)).fit(cov_type="HC3")

    # repeated 10-fold CV, used for out-of-sample r2, and mean absolute error
    cv_scores = []
    cv_errors = []
    for repeat in range(10):
        folds = KFold(n_splits=10, shuffle=True, random_state=repeat)
        predicted = cross_val_predict(LinearRegression(), X, y, cv=folds)
        cv_scores.append(r2_score(y, predicted))
        cv_errors.append(mean_absolute_error(y, predicted))

    return model, np.mean(cv_scores), np.mean(cv_errors)


# one row of the results table
def summarize(name, run_data, predictors):
    model, cv_r2, cv_mae = fit_model(run_data, predictors)
    return {
        "run": name,
        "n": len(run_data),
        "adj_r2": model.rsquared_adj,
        "cv_r2": cv_r2,
        "cv_mae": cv_mae,
        "beyond_dev_coef": model.params["beyond_developers"],
        "beyond_dev_p": model.pvalues["beyond_developers"],
        "groups_coef": model.params["groups"],
        "groups_p": model.pvalues["groups"],
    }


april = get_month_data("2026-04-01")
may = get_month_data("2026-05-01")

# average april and may
april_may_average = ((april + may) / 2).dropna()
model_data = build_model_data(april_may_average)
print(f"countries in the model: {len(model_data)}\n")


baseline_predictors = ["beyond_developers", "services", "log_gdp", "groups"]
simple_predictors = ["beyond_developers", "groups"]

# 5 countries the simple model fits worst, dropped in one of the checks below
simple_model, _, _ = fit_model(model_data, simple_predictors)
outlier_countries = simple_model.resid.abs().nlargest(5).index

# samples to run the simple model on
samples = {
    "full sample": model_data,
    "April only": build_model_data(april),
    "May only": build_model_data(may),
    "18+ groups": model_data[model_data["groups"] >= 18],
    "without basket countries": model_data[~model_data.index.isin(basket_countries)],
    "without 5 largest residuals": model_data[~model_data.index.isin(outlier_countries)],
}

# baseline first, then the simple model on each sample
run_output = [summarize("baseline", model_data, baseline_predictors)]
for name, sample in samples.items():
    run_output.append(summarize(f"simple, {name}", sample, simple_predictors))

print(pd.DataFrame(run_output).round(3).to_string(index=False))
print(f"\n5 largest residuals removed: {list(outlier_countries)}")

average_guess_error = (model_data["non_tech_share"] - model_data["non_tech_share"].mean()).abs().mean()
print(f"guessing the average misses by {average_guess_error:.2f} points on average")

# print residual information
residuals = pd.DataFrame({
    "actual": model_data["non_tech_share"],
    "predicted": simple_model.fittedvalues,
    "residual": simple_model.resid,
}).sort_values("residual")

print("\nlargest below prediction (more technical than expected):")
print(residuals.head(10).round(1).to_string())

print("\nlargest above prediction (less technical than expected):")
print(residuals.tail(10).round(1).to_string())

# compare combinations of all 4 predictors
candidates = ["beyond_developers", "services", "log_gdp", "groups"]
search_results = []
for size in range(1, len(candidates) + 1):
    for combo in combinations(candidates, size):
        _, cv_r2, _ = fit_model(model_data, list(combo))
        search_results.append({"predictors": ", ".join(combo), "cv_r2": cv_r2})

print("\nall combinations:")
print(pd.DataFrame(search_results).sort_values("cv_r2", ascending=False).round(3).to_string(index=False))

# scatter plot to show usage beyond developers vs non-technical share
figures_path = Path(__file__).resolve().parent.parent / "figures"

fig, ax = plt.subplots(figsize=(6, 5))
ax.scatter(model_data["beyond_developers"], model_data["non_tech_share"], color="gray", s=20)

# add trend line
slope, intercept = np.polyfit(model_data["beyond_developers"], model_data["non_tech_share"], 1)
trend_x = np.linspace(model_data["beyond_developers"].min(), model_data["beyond_developers"].max(), 100)
ax.plot(trend_x, intercept + slope * trend_x, color="blue", linewidth=2)

ax.set_xlabel("Adoption beyond developers (log usage above developer prediction)")
ax.set_ylabel("Non-technical share in %")
ax.set_title("More usage beyond developers, more non-technical work")

fig.savefig(figures_path / "result_figures" / "model_scatter.png", dpi=200, bbox_inches="tight")