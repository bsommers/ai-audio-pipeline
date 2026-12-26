#!/usr/bin/env bash
# Token-cheap, composable, hierarchical verification runner. Prints ONE line; details live in files.
#   scripts/verify.sh                        full: lint, smoke, unit, integration, system, perf, stress, torture, security
#   scripts/verify.sh --quick                fast gate: lint, smoke, unit
#   scripts/verify.sh --tier t1,t2           run all stages in comma-separated tiers (e.g. smoke,unit or perf,stress,torture)
#   scripts/verify.sh --only s1 [s2...]      cherry-pick specific stages (see --list)
#   scripts/verify.sh --match PATTERN        cherry-pick test case/function name pattern (combine with --only or --tier)
#   scripts/verify.sh --failed               re-run only stages that failed last run
#   scripts/verify.sh --list                 list stage<TAB>tier inventory
#   scripts/verify.sh --status               print last one-line result (no run)
#   scripts/verify.sh --report               print markdown report from last run
# Result tree (target/verify/):
#   STATUS            PASS | FAIL            (read this first)
#   summary.tsv       stage<TAB>tier<TAB>PASS|FAIL<TAB>secs   (read on FAIL)
#   report.md         human-readable hierarchical report
#   junit.xml         JUnit XML summary for CI / test tooling
#   <stage>/status    PASS|FAIL   <stage>/fail.txt  compact failure excerpt (<=40 lines)
#   <stage>/log       full output (read only if fail.txt is not enough)
# Exit code: 0 all pass, 1 any fail, 2 usage.
set -uo pipefail
cd "$(dirname "$0")/.."
OUT=target/verify
mkdir -p "$OUT"

if [ -x ".venv/bin/python" ]; then
  PYTHON_BIN=".venv/bin/python"
else
  PYTHON_BIN="${PYTHON:-$(command -v python3 2>/dev/null || command -v python 2>/dev/null || echo python3)}"
fi
run_tool() {
  local tool="$1"
  shift
  if [ -x ".venv/bin/$tool" ]; then
    ".venv/bin/$tool" "$@"
  elif command -v "$tool" >/dev/null 2>&1; then
    "$tool" "$@"
  else
    "$PYTHON_BIN" -m "$tool" "$@"
  fi
}

# Emit "stage<TAB>tier" pairs. Auto-discovers tests/<tier>/* and top-level tests/*.
all_stages() {
  echo -e "lint\tlint"
  local t f b
  for t in smoke unit integration system perf stress torture security; do
    if [ -d "tests/$t" ]; then
      for f in "tests/$t"/test_*.py "tests/$t"/*_test.py; do
        [ -e "$f" ] || continue
        b=$(basename "$f"); b="${b%.*}"
        echo -e "${t}:${b}\t${t}"
      done
    fi
  done
  for f in tests/test_*.py; do
    [ -e "$f" ] || continue
    b=$(basename "$f"); b="${b%.*}"
    echo -e "integration:${b}\tintegration"
  done
}

stage_tier() {
  all_stages | awk -F'\t' -v s="$1" '$1==s{print $2}'
}

run_stage() {
  local stage="$1" pattern="$2" target
  local tier="${stage%%:*}" name="${stage#*:}"
  case "$stage" in
    lint) run_tool ruff check . && run_tool mypy src tests; return ;;
    unit) target=tests/unit ;;
    *)
      target="tests/$tier/$name.py"
      if [ "$tier" = integration ] && [ ! -f "$target" ]; then
        target="tests/$name.py"
      fi ;;
  esac
  set -- -q -rs "$target"
  if [ -n "$pattern" ]; then set -- "$@" -k "$pattern"; fi
  run_tool pytest "$@"
}

xml_escape() {
  # Bash 5.2+ otherwise substitutes the match for & in XML entity names.
  shopt -u patsub_replacement 2>/dev/null || true
  local s="$1"
  s="${s//&/&amp;}"
  s="${s//</&lt;}"
  s="${s//>/&gt;}"
  s="${s//\"/&quot;}"
  printf '%s' "$s"
}

line() {
  [ -f "$OUT/summary.tsv" ] || { echo "NORUN"; return; }
  if [ ! -s "$OUT/summary.tsv" ]; then echo "FAIL 0/0 empty-summary"; return 1; fi
  local n p f secs
  n=$(awk 'END {print NR}' "$OUT/summary.tsv"); f=$(grep -c $'\tFAIL\t' "$OUT/summary.tsv" || true); p=$((n-f))
  secs=$(awk -F'\t' '{s+=$4} END{print s+0}' "$OUT/summary.tsv")
  if [ "$f" -eq 0 ]; then echo "PASS $p/$n ${secs}s"
  else echo "FAIL $f/$n: $(awk -F'\t' '$3=="FAIL"{printf "%s ",$1}' "$OUT/summary.tsv")-> $OUT/<stage>/fail.txt"; fi
}

write_reports() {
  [ -f "$OUT/summary.tsv" ] || return
  local status_line
  status_line=$(line)
  {
    echo "# Verification Report"
    echo ""
    echo "**Result:** \`$status_line\`"
    echo ""
    echo "| Stage | Tier | Status | Time (s) | Log / Failure Excerpt |"
    echo "|---|---|---|---|---|"
    awk -F'\t' -v out="$OUT" '{
      s = $1; gsub(/:/, "_", s)
      ref = ($3 == "FAIL") ? out "/" s "/fail.txt" : out "/" s "/log"
      printf "| `%s` | `%s` | **%s** | %ss | `%s` |\n", $1, $2, $3, $4, ref
    }' "$OUT/summary.tsv"
  } >"$OUT/report.md"

  local n f secs
  n=$(awk 'END {print NR}' "$OUT/summary.tsv"); f=$(grep -c $'\tFAIL\t' "$OUT/summary.tsv" || true)
  secs=$(awk -F'\t' '{s+=$4} END{print s+0}' "$OUT/summary.tsv")
  {
    echo "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
    echo "<testsuites tests=\"$n\" failures=\"$f\" time=\"$secs\">"
    echo "  <testsuite name=\"verify\" tests=\"$n\" failures=\"$f\" time=\"$secs\">"
    while IFS=$'\t' read -r stg tr st sc; do
      local esc_stg esc_tr
      esc_stg=$(xml_escape "$stg")
      esc_tr=$(xml_escape "$tr")
      echo "    <testcase name=\"$esc_stg\" classname=\"$esc_tr\" time=\"$sc\">"
      if [ "$st" = "FAIL" ]; then
        local body
        body=$(cat "$OUT/${stg//:/_}/fail.txt" 2>/dev/null || true)
        body="${body//]]>/]]]]><![CDATA[>}"
        echo "      <failure message=\"stage $esc_stg failed\"><![CDATA[$body]]></failure>"
      fi
      echo "    </testcase>"
    done <"$OUT/summary.tsv"
    echo "  </testsuite>"
    echo "</testsuites>"
  } >"$OUT/junit.xml"
}

mode=full; stages=(); tiers_csv=""; match_pat=""
while [ $# -gt 0 ]; do
  case "$1" in
    --quick)  mode=tier; tiers_csv="lint,smoke,unit"; shift ;;
    --tier|--match)
              if [ $# -lt 2 ] || [[ "$2" == --* ]] || [ -z "$2" ]; then
                echo "$1 requires a value" >&2; exit 2
              fi
              if [ "$1" = --tier ]; then mode=tier; tiers_csv="$2"
              else match_pat="$2"; fi
              shift 2 ;;
    --failed) mode=failed; shift ;;
    --list)   all_stages; exit 0 ;;
    --status) line; exit 0 ;;
    --report) [ -f "$OUT/report.md" ] && cat "$OUT/report.md" || line; exit 0 ;;
    --only)   mode=only; shift
              while [ $# -gt 0 ] && [[ "$1" != --* ]]; do stages+=("$1"); shift; done ;;
    *)        sed -n '2,18p' "$0"; exit 2 ;;
  esac
done

case $mode in
  full)
    while IFS= read -r line_stg; do [ -n "$line_stg" ] && stages+=("$line_stg"); done < <(all_stages | cut -f1) ;;
  tier)
    while IFS= read -r line_stg; do [ -n "$line_stg" ] && stages+=("$line_stg"); done < <(all_stages | awk -F'\t' -v tl=",$tiers_csv," 'index(tl, ","$2",")>0{print $1}') ;;
  failed)
    while IFS= read -r line_stg; do [ -n "$line_stg" ] && stages+=("$line_stg"); done < <(awk -F'\t' '$3=="FAIL"{print $1}' "$OUT/summary.tsv" 2>/dev/null)
    [ ${#stages[@]} -eq 0 ] && { echo "PASS nothing-failed"; exit 0; } ;;
esac

[ ${#stages[@]} -eq 0 ] && { echo "no stages matched (try --list)"; exit 2; }

new=$(mktemp "$OUT/summary.XXXXXXXX") || exit 1
for s in "${stages[@]}"; do
  tr=$(stage_tier "$s")
  if [ "$s" = unit ]; then tr=unit; fi
  if [ -z "$tr" ]; then
    echo "unknown stage: $s (try --list)"; rm -f "$new"; exit 2
  fi
  d="$OUT/${s//:/_}"; rm -rf "$d"; mkdir -p "$d"
  t0=$SECONDS
  if run_stage "$s" "$match_pat" >"$d/log" 2>&1; then st=PASS; else st=FAIL; fi
  echo "$st" >"$d/status"
  if [ "$st" = FAIL ]; then
    if [ "$s" = perf:test_pipeline_budgets ]; then tail -n 25 "$d/log" >&2; fi
    { grep -E '^(error|warning|FAIL|FAILED|E   )(\[|:| )|AssertionError|error:' "$d/log" || tail -n 25 "$d/log"; } \
      | awk '!seen[$0]++' | head -40 >"$d/fail.txt"
  fi
  printf '%s\t%s\t%s\t%s\n' "$s" "$tr" "$st" $((SECONDS-t0)) >>"$new"
done

if [ "$mode" = full ] || [ ! -f "$OUT/summary.tsv" ]; then
  sort -u -k1,1 "$new" >"$OUT/summary.tsv"
else
  { grep -vFf <(printf '%s\t\n' "${stages[@]}") "$OUT/summary.tsv" 2>/dev/null || true; cat "$new"; } | sort -u -k1,1 >"$OUT/summary.tsv.tmp"
  mv "$OUT/summary.tsv.tmp" "$OUT/summary.tsv"
fi
rm -f "$new"
write_reports
r=$(line); echo "${r%% *}" >"$OUT/STATUS"; echo "$r"
[ "${r%% *}" = PASS ]
