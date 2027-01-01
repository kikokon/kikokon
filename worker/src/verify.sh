# Führt die übergebenen Befehle nacheinander aus. Das Backend wertet die Zeilen TW_VERIFY_... als Nachweis.
exec 2>&1
git="git -c core.fsmonitor=false"
printf 'TW_VERIFY_HEAD=%s\n' "$($git rev-parse HEAD)"
printf 'TW_VERIFY_DIRTY=%s\n' "$($git status --porcelain --untracked-files=all | wc -l | tr -d ' ')"
for command in "$@"; do
    printf '+ %s\n' "$command"
    bash -c "$command" < /dev/null
    code=$?
    if [ "$code" != 0 ]; then
        printf '\nTW_VERIFY_FAILED=%s\n' "$code"
        exit "$code"
    fi
done
printf '\nTW_VERIFY_OK\n'
