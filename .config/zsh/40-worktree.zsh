emulate -L zsh 2>/dev/null || true

_wt_parse_porcelain() {
  emulate -L zsh
  _WT_PORCELAIN_PATHS=(); _WT_PORCELAIN_BRANCHES=(); _WT_PORCELAIN_BARE=(); _WT_PRIMARY_ROOT=""
  local repo="$1"
  local -a p_paths=() p_branches=() p_bare=()
  local cur_path="" cur_branch="" cur_bare=0 cur_detached=0
  local line val primary=""
  local porcelain
  porcelain=$(git -C "$repo" worktree list --porcelain 2>/dev/null) || return 1
  while IFS= read -r line; do
    if [[ -z "$line" ]]; then
      if [[ -n "$cur_path" ]]; then
        p_paths+=("$cur_path")
        p_branches+=("$cur_branch")
        p_bare+=("$cur_bare")
        if [[ -z "$primary" && "$cur_bare" == 0 ]]; then
          primary="$cur_path"
        fi
      fi
      cur_path=""; cur_branch=""; cur_bare=0; cur_detached=0
      continue
    fi
    case "$line" in
      "worktree "*)
        cur_path="${line#worktree }"
        ;;
      "branch "*)
        val="${line#branch }"
        if [[ "$val" == refs/heads/* ]]; then
          cur_branch="${val#refs/heads/}"
        else
          cur_branch="$val"
        fi
        ;;
      detached)
        cur_detached=1
        cur_branch="(detached)"
        ;;
      bare)
        cur_bare=1
        ;;
    esac
  done <<< "$porcelain"
  # last record without trailing blank
  if [[ -n "$cur_path" ]]; then
    p_paths+=("$cur_path")
    p_branches+=("$cur_branch")
    p_bare+=("$cur_bare")
    if [[ -z "$primary" && "$cur_bare" == 0 ]]; then
      primary="$cur_path"
    fi
  fi
  # expose via globals
  _WT_PORCELAIN_PATHS=("${p_paths[@]}")
  _WT_PORCELAIN_BRANCHES=("${p_branches[@]}")
  _WT_PORCELAIN_BARE=("${p_bare[@]}")
  _WT_PRIMARY_ROOT="$primary"
}

_wt_slug_match() {
  emulate -L zsh
  local branch="$1"
  echo "${branch//\//-}"
}

wt() {
  emulate -L zsh
  local cwd_real="${PWD:A}"
  local home_real="${HOME:A}"
  local dotfiles_real="${home_real}/.dotfiles"

  if [[ "$cwd_real" == "$home_real" ]]; then
    print -u2 "wt: refusing to scan \$HOME ($home_real)"
    return 1
  fi
  if [[ "$cwd_real" == "$dotfiles_real" || "$cwd_real" == "${dotfiles_real}"/* ]]; then
    print -u2 "wt: refusing inside .dotfiles ($dotfiles_real)"
    return 1
  fi

  # Check if inside git repo
  if git -C "$cwd_real" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    _wt_repo_mode "$@"
    return $?
  else
    _wt_workspace_mode "$@"
    return $?
  fi
}

_wt_repo_mode() {
  emulate -L zsh
  local repo cwd_real="${PWD:A}"
  repo="$cwd_real"
  _wt_parse_porcelain "$repo" || return 1
  local primary="$_WT_PRIMARY_ROOT"
  local -a paths=("${_WT_PORCELAIN_PATHS[@]}")
  local -a branches=("${_WT_PORCELAIN_BRANCHES[@]}")
  local -a bare=("${_WT_PORCELAIN_BARE[@]}")
  local n=${#paths[@]}

  # handle wt - / wt root
  if [[ "$1" == "-" || "$1" == "root" ]]; then
    builtin cd -- "$primary"
    return $?
  fi

  if [[ $# -eq 0 ]]; then
    _wt_interactive_or_list_repo "$repo" paths branches bare
    return $?
  fi

  # query
  local query="$1"
  local slug branches_i branch
  local -a matched_indices=()
  local i
  for i in {1..$n}; do
    if [[ "${bare[$i]}" == 1 ]]; then continue; fi
    branch="${branches[$i]}"
    local basename="${paths[$i]##*/}"
    slug=$(_wt_slug_match "$branch")
    # exact match on branch, slug, basename
    if [[ "$query" == "$branch" || "$query" == "$slug" || "$query" == "$basename" ]]; then
      matched_indices=($i)
      break
    fi
  done
  if [[ ${#matched_indices[@]} -eq 0 ]]; then
    for i in {1..$n}; do
      if [[ "${bare[$i]}" == 1 ]]; then continue; fi
      branch="${branches[$i]}"
      local basename="${paths[$i]##*/}"
      slug=$(_wt_slug_match "$branch")
      if [[ "$branch" == *"$query"* || "$slug" == *"$query"* || "$basename" == *"$query"* ]]; then
        matched_indices+=($i)
      fi
    done
  fi

  if [[ ${#matched_indices[@]} -eq 0 ]]; then
    print -u2 "wt: no worktree matching '$query'"
    return 1
  fi
  if [[ ${#matched_indices[@]} -eq 1 ]]; then
    local idx=${matched_indices[1]}
    builtin cd -- "${paths[$idx]}"
    return $?
  fi
  # multiple matches
  if command -v fzf >/dev/null 2>&1 && { [[ -t 0 && -t 1 ]] || [[ -n "${WT_FORCE_FZF:-}" ]] }; then
    local line selected
    local -a lines=()
    for i in "${matched_indices[@]}"; do
      local label="${branches[$i]:-(detached)}"
      lines+=("${label}"$'\t'"${paths[$i]}")
    done
    line=$(printf '%s\n' "${lines[@]}" | fzf)
    [[ -z "$line" ]] && return 1
    selected="${line##*$'\t'}"
    builtin cd -- "$selected"
    return $?
  fi
  if [[ -t 0 && -t 1 ]]; then
    local idx choice
    local j=1
    for i in "${matched_indices[@]}"; do
      print -u2 "$j) ${branches[$i]:-(detached)} ${paths[$i]}"
      j=$((j+1))
    done
    printf "select: " >&2
    read choice
    if [[ "$choice" -ge 1 && "$choice" -le ${#matched_indices[@]} ]] 2>/dev/null; then
      local sel_idx=${matched_indices[$choice]}
      builtin cd -- "${paths[$sel_idx]}"
      return $?
    fi
    return 1
  fi
  # non-interactive: list candidates to stderr
  for i in "${matched_indices[@]}"; do
    print -u2 "${branches[$i]}\t${paths[$i]}"
  done
  return 1
}

_wt_interactive_or_list_repo() {
  emulate -L zsh
  local repo="$1"
  shift
  # We receive arrays via globals instead; use passed or globals
  local -a paths=("${_WT_PORCELAIN_PATHS[@]}")
  local -a branches=("${_WT_PORCELAIN_BRANCHES[@]}")
  local -a bare=("${_WT_PORCELAIN_BARE[@]}")
  local n=${#paths[@]}
  local i

  if command -v fzf >/dev/null 2>&1 && { [[ -t 0 && -t 1 ]] || [[ -n "${WT_FORCE_FZF:-}" ]] }; then
    local line selected
    local -a lines=()
    for i in {1..$n}; do
      if [[ "${bare[$i]}" == 1 ]]; then continue; fi
      local label="${branches[$i]:-(detached)}"
      [[ -z "$label" ]] && label="(detached)"
      lines+=("${label}"$'\t'"${paths[$i]}")
    done
    line=$(printf '%s\n' "${lines[@]}" | fzf)
    [[ -z "$line" ]] && return 1
    selected="${line##*$'\t'}"
    builtin cd -- "$selected"
    return $?
  fi
  if [[ -t 0 && -t 1 ]]; then
    local j=1 choice
    for i in {1..$n}; do
      if [[ "${bare[$i]}" == 1 ]]; then continue; fi
      local label="${branches[$i]:-(detached)}"
      [[ -z "$label" ]] && label="(detached)"
      print -u2 "$j) $label ${paths[$i]}"
      j=$((j+1))
    done
    printf "select: " >&2
    read choice
    if [[ "$choice" -ge 1 && "$choice" -le $((j-1)) ]] 2>/dev/null; then
      local idx=0 cnt=0
      for i in {1..$n}; do
        if [[ "${bare[$i]}" == 1 ]]; then continue; fi
        cnt=$((cnt+1))
        if [[ $cnt -eq $choice ]]; then idx=$i; break; fi
      done
      builtin cd -- "${paths[$idx]}"
      return $?
    fi
    return 1
  fi
  # non-interactive tabular list
  for i in {1..$n}; do
    if [[ "${bare[$i]}" == 1 ]]; then continue; fi
    local label="${branches[$i]:-(detached)}"
    [[ -z "$label" ]] && label="(detached)"
    printf '%s\t%s\n' "$label" "${paths[$i]}"
  done
  return 0
}

_wt_workspace_mode() {
  emulate -L zsh
  local cwd_real="${PWD:A}"
  local -a repos=()
  local d r j
  for d in "$cwd_real"/*(/N); do
    [[ -e "$d/.git" ]] && repos+=("$d")
  done
  if [[ ${#repos[@]} -eq 0 ]]; then
    print -u2 "wt: no repositories found in $cwd_real"
    return 1
  fi

  # if first arg matches a repo basename
  if [[ $# -ge 1 ]]; then
    local q="$1"
    local matched_repo=""
    for d in "${repos[@]}"; do
      if [[ "${d:t}" == "$q" ]]; then matched_repo="$d"; break; fi
    done
    if [[ -n "$matched_repo" ]]; then
      if [[ $# -eq 1 ]]; then
        _wt_parse_porcelain "$matched_repo" || return 1
        (( ${#_WT_PORCELAIN_PATHS[@]} > 0 )) || return 1
        local cnt=0
        local i
        for i in {1..${#_WT_PORCELAIN_PATHS[@]}}; do
          [[ "${_WT_PORCELAIN_BARE[$i]}" == 1 ]] && continue
          cnt=$((cnt+1))
        done
        if [[ $cnt -eq 1 ]]; then
          builtin cd -- "$matched_repo"
          return $?
        fi
        # otherwise list/interactive within that repo
        _wt_interactive_or_list_repo "$matched_repo"
        return $?
      else
        # delegate to repo mode: wt <repo> <query|-|root>
        local subquery="$2"
        _wt_parse_porcelain "$matched_repo" || return 1
        (( ${#_WT_PORCELAIN_PATHS[@]} > 0 )) || return 1
        local primary="$_WT_PRIMARY_ROOT"
        if [[ "$subquery" == "-" || "$subquery" == "root" ]]; then
          builtin cd -- "$primary"
          return $?
        fi
        # reuse matching logic
        local -a paths=("${_WT_PORCELAIN_PATHS[@]}")
        local -a branches=("${_WT_PORCELAIN_BRANCHES[@]}")
        local -a bare=("${_WT_PORCELAIN_BARE[@]}")
        local n=${#paths[@]}
        local -a matched_indices=()
        local i branch slug
        for i in {1..$n}; do
          [[ "${bare[$i]}" == 1 ]] && continue
          branch="${branches[$i]}"
          local bn="${paths[$i]##*/}"
          slug=$(_wt_slug_match "$branch")
          if [[ "$subquery" == "$branch" || "$subquery" == "$slug" || "$subquery" == "$bn" ]]; then
            matched_indices=($i); break
          fi
        done
        if [[ ${#matched_indices[@]} -eq 0 ]]; then
          for i in {1..$n}; do
            [[ "${bare[$i]}" == 1 ]] && continue
            branch="${branches[$i]}"
            local bn="${paths[$i]##*/}"
            slug=$(_wt_slug_match "$branch")
            if [[ "$branch" == *"$subquery"* || "$slug" == *"$subquery"* || "$bn" == *"$subquery"* ]]; then
              matched_indices+=($i)
            fi
          done
        fi
        if [[ ${#matched_indices[@]} -eq 0 ]]; then print -u2 "wt: no worktree matching '$subquery'"; return 1; fi
        if [[ ${#matched_indices[@]} -eq 1 ]]; then builtin cd -- "${paths[${matched_indices[1]}]}"; return $?; fi
        for i in "${matched_indices[@]}"; do print -u2 "${branches[$i]}\t${paths[$i]}"; done
        return 1
      fi
    fi
    # query across all repos
    # collect all worktrees
    local -a all_paths=() all_branches=() all_repos=()
    local r
    for r in "${repos[@]}"; do
      _wt_parse_porcelain "$r" || continue
      (( ${#_WT_PORCELAIN_PATHS[@]} > 0 )) || continue
      for j in {1..${#_WT_PORCELAIN_PATHS[@]}}; do
        [[ "${_WT_PORCELAIN_BARE[$j]}" == 1 ]] && continue
        all_paths+=("${_WT_PORCELAIN_PATHS[$j]}")
        all_branches+=("${_WT_PORCELAIN_BRANCHES[$j]}")
        all_repos+=("${r:t}")
      done
    done
    local query="$1"
    local -a matched=()
    local k
    for k in {1..${#all_paths[@]}}; do
      local br="${all_branches[$k]}"
      local bn="${all_paths[$k]##*/}"
      local sl=$(_wt_slug_match "$br")
      if [[ "$query" == "$br" || "$query" == "$sl" || "$query" == "$bn" ]]; then matched=($k); break; fi
    done
    if [[ ${#matched[@]} -eq 0 ]]; then
      for k in {1..${#all_paths[@]}}; do
        local br="${all_branches[$k]}"
        local bn="${all_paths[$k]##*/}"
        local sl=$(_wt_slug_match "$br")
        if [[ "$br" == *"$query"* || "$sl" == *"$query"* || "$bn" == *"$query"* ]]; then matched+=($k); fi
      done
    fi
    if [[ ${#matched[@]} -eq 0 ]]; then print -u2 "wt: no worktree matching '$query'"; return 1; fi
    if [[ ${#matched[@]} -eq 1 ]]; then builtin cd -- "${all_paths[${matched[1]}]}"; return $?; fi
    for k in "${matched[@]}"; do print -u2 "${all_branches[$k]}\t${all_paths[$k]}"; done
    return 1
  fi

  # bare wt across all repos
  # if fzf
  if command -v fzf >/dev/null 2>&1 && { [[ -t 0 && -t 1 ]] || [[ -n "${WT_FORCE_FZF:-}" ]] }; then
    local -a lines=()
    for r in "${repos[@]}"; do
      _wt_parse_porcelain "$r" || continue
      (( ${#_WT_PORCELAIN_PATHS[@]} > 0 )) || continue
      for j in {1..${#_WT_PORCELAIN_PATHS[@]}}; do
        [[ "${_WT_PORCELAIN_BARE[$j]}" == 1 ]] && continue
        local br="${_WT_PORCELAIN_BRANCHES[$j]:-(detached)}"
        [[ -z "$br" ]] && br="(detached)"
        lines+=("${r:t}"$'\t'"$br"$'\t'"${_WT_PORCELAIN_PATHS[$j]}")
      done
    done
    local line=$(printf '%s\n' "${lines[@]}" | fzf)
    [[ -z "$line" ]] && return 1
    local selected="${line##*$'\t'}"
    builtin cd -- "$selected"
    return $?
  fi
  if [[ -t 0 && -t 1 ]]; then
    # numbered
    local -a all_lines=()
    for r in "${repos[@]}"; do
      _wt_parse_porcelain "$r" || continue
      (( ${#_WT_PORCELAIN_PATHS[@]} > 0 )) || continue
      for j in {1..${#_WT_PORCELAIN_PATHS[@]}}; do
        [[ "${_WT_PORCELAIN_BARE[$j]}" == 1 ]] && continue
        local br="${_WT_PORCELAIN_BRANCHES[$j]:-(detached)}"
        [[ -z "$br" ]] && br="(detached)"
        all_lines+=("${r:t}"$'\t'"$br"$'\t'"${_WT_PORCELAIN_PATHS[$j]}")
      done
    done
    local idx=1
    for line in "${all_lines[@]}"; do print -u2 "$idx) $line"; idx=$((idx+1)); done
    local choice; printf "select: " >&2; read choice
    if [[ "$choice" -ge 1 && "$choice" -le ${#all_lines[@]} ]] 2>/dev/null; then
      local sel="${all_lines[$choice]}"
      sel="${sel##*$'\t'}"
      builtin cd -- "$sel"
      return $?
    fi
    return 1
  fi
  # non-interactive tabular
  for r in "${repos[@]}"; do
    _wt_parse_porcelain "$r" || continue
    (( ${#_WT_PORCELAIN_PATHS[@]} > 0 )) || continue
    for j in {1..${#_WT_PORCELAIN_PATHS[@]}}; do
      [[ "${_WT_PORCELAIN_BARE[$j]}" == 1 ]] && continue
      local br="${_WT_PORCELAIN_BRANCHES[$j]:-(detached)}"
      [[ -z "$br" ]] && br="(detached)"
      printf '%s\t%s\t%s\n' "${r:t}" "$br" "${_WT_PORCELAIN_PATHS[$j]}"
    done
  done
  return 0
}
