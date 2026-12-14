export const moduleStatusLabels = {
  complete: "Complete",
  limited: "Limited",
  unavailable: "Unavailable",
  skipped: "Skipped",
  not_applicable: "Not applicable",
};

export function editingCoverage(manipulation) {
  const checks = Object.entries(manipulation?.checks || {});
  const completed = checks.filter(([, check]) => ["review", "no_indicator"].includes(check.status)).length;
  const applicable = checks.filter(([, check]) => check.status !== "not_applicable").length;
  return {
    checks,
    partial: completed < applicable,
    summary: applicable ? `${completed} of ${applicable} editing checks completed` : null,
  };
}

export function sourceSearchSummary(search, health) {
  const module = health?.modules?.find(({ module }) =>
    module === "Reverse image search" || module === "Online source search",
  );
  const matches = search?.total_matches ?? 0;
  const matchLabel = `${matches} match${matches === 1 ? "" : "es"}`;
  const providerStatuses = (search?.regions || [])
    .flatMap((region) => region.providers || [])
    .map((provider) => provider.status)
    .filter((status) => status && status !== "not_configured");
  const anySucceeded = providerStatuses.includes("ok");
  const anyFailed = providerStatuses.some((status) => status !== "ok");

  let status = search?.status || module?.status;
  if (status === "unavailable" || (anyFailed && !anySucceeded)) {
    status = "unavailable";
  } else if (status !== "skipped" && status !== "not_applicable") {
    if (search?.enabled === false) status = "disabled";
    else if (anyFailed || (status === "limited" && (search?.status || !anySucceeded))) status = "limited";
    else if (status !== "complete") status = anySucceeded ? "complete" : "unavailable";
  }

  if (status === "complete") {
    return {
      status,
      label: matches ? `${matchLabel} found` : "Complete · no matches",
      tone: matches ? "warning" : "ok",
    };
  }

  const label = status === "disabled" ? "Disabled" : (moduleStatusLabels[status] || "Unavailable");
  return {
    status,
    label: matches ? `${label} · ${matchLabel} found` : label,
    tone: matches ? "warning" : "neutral",
    message: (search?.status ? search.message : module?.message) || (anyFailed ? (
      anySucceeded ? "One or more search providers did not complete." : "No search provider completed."
    ) : search?.message),
  };
}
