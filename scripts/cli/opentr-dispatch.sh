#!/usr/bin/env bash
# The opentr.sh command table: one case arm per subcommand.
# Sourced by opentr.sh, never run on its own.

# Usage: opentr_dispatch <command> [args]
opentr_dispatch() {
    case "$1" in
        start)
            shift          # Remove 'start' command
            start_app "$@" # Pass all remaining arguments
            ;;

        stop)
            if [ "${2:-}" = "--fresh" ]; then
                fresh_stop "${3:-default}"
            else
                echo "🛑 Stopping all containers..."
                # Stop containers from both dev and prod compose chains, plus any stragglers.
                # Using MAX_COMPOSE_FILES with conflicting overlays (prod + override) can fail
                # silently, so we run each chain separately.
                stop_all_containers down
                echo "✅ All containers stopped."
            fi
            ;;

        reset)
            shift # Remove 'reset' command
            echo "⚠️ Warning: This will delete all data! Continue? (y/n)"
            read -r confirm
            if [[ $confirm =~ ^[Yy]$ ]]; then
                reset_and_init "$@" # Pass all remaining arguments
            else
                echo "❌ Reset cancelled."
                exit 1
            fi
            ;;

        logs)
            shift
            # On a home footprint an absorbed worker has no container: say which one runs its queues.
            # COMPOSE_FILE is optional (.env may omit it) and set -u aborts on an unset read.
            local compose_file_env="${COMPOSE_FILE:-}"
            if [ $# -eq 1 ] && footprint_logs_hint ./opentr.sh "$1" "${compose_file_env%%:*}"; then
                return 0
            fi
            service_cmd_run logs "$@"
            ;;

        status)
            if [ "${2:-}" = "--fresh" ]; then
                fresh_status "${3:-default}"
            else
                echo "📊 Container status:"
                docker compose ps
            fi
            ;;

        data-paths)
            print_data_paths
            ;;

        fresh-list)
            fresh_list "${2:-}"
            ;;

        test-cleanup)
            shift
            exec ./scripts/dev/cleanup-test-leftovers.sh "$@"
            ;;

        scale-data)
            shift
            exec ./scripts/bench/scale-data.sh "$@"
            ;;

        fresh-destroy)
            shift
            _fd_name=""
            _fd_yes=""
            _fd_keep=""
            for _fd_arg in "$@"; do
                case "$_fd_arg" in
                    --yes | -y) _fd_yes="yes" ;;
                    --keep-images) _fd_keep="yes" ;;
                    *) [ -z "$_fd_name" ] && _fd_name="$_fd_arg" ;;
                esac
            done
            fresh_destroy "$_fd_name" "$_fd_yes" "$_fd_keep"
            ;;

        shell)
            shift
            service_cmd_run shell "$@"
            ;;

        engine | engine-tune)
            engine_dispatch "$@"
            ;;

        backup)
            shift
            backup_restore_run backup "$@"
            ;;

        restore)
            shift
            backup_restore_run restore "$@"
            ;;

        restart-backend)
            shift
            restart_backend "$@"
            ;;

        restart-frontend)
            shift
            restart_frontend "$@"
            ;;

        restart-all)
            shift
            restart_all "$@"
            ;;

        restart-db)
            shift
            restart_db "$@"
            ;;

        rebuild-backend)
            opentr_cmd_rebuild_backend "$@"
            ;;

        rebuild-frontend)
            # Takes no options: an ignored --fresh/--dry-run used to rebuild the DEFAULT stack for real.
            shift || true
            [ $# -eq 0 ] || {
                echo "❌ rebuild-frontend takes no options (got: $*); for a --fresh stack re-run: ./opentr.sh start dev --fresh <name>" >&2; exit 2
            }
            echo "🔨 Rebuilding frontend + docs services..."
            # --no-deps keeps data containers untouched; docs rides along so the two images never drift.
            # Same exit-code gap as rebuild-backend above -- check it explicitly.
            if ! docker compose up -d --build --no-deps frontend docs; then
                echo "❌ Frontend/docs rebuild failed (docker compose build/up exited non-zero) -- see the output above."
                exit 1
            fi
            echo "✅ Frontend + docs services rebuilt successfully."
            ;;

        remove)
            shift
            reject_args remove -- "$@" || exit $?
            echo "⚠️ Warning: This will remove all data volumes! Continue? (y/n)"
            read -r confirm
            if [[ $confirm =~ ^[Yy]$ ]]; then
                remove_system
            else
                echo "❌ Remove cancelled."
                exit 1
            fi
            ;;

        purge)
            shift
            reject_args purge -- "$@" || exit $?
            echo "⚠️ WARNING: This will remove EVERYTHING including images! Continue? (y/n)"
            read -r confirm
            if [[ $confirm =~ ^[Yy]$ ]]; then
                purge_system
            else
                echo "❌ Purge cancelled."
                exit 1
            fi
            ;;

        health)
            shift
            reject_args health -- "$@" || exit $?
            check_health
            ;;

        healthcheck-all)
            # Same probes as `health`, but exits non-zero on any failure so scripts and
            # CI can gate on it. `health` stays a human-readable status dump.
            shift
            reject_args healthcheck-all --json -- "$@" || exit $?
            healthcheck_all "${1:-}"
            ;;

        build)
            shift
            reject_args build -- "$@" || exit $?
            echo "🔨 Rebuilding containers..."
            detect_and_configure_hardware

            # Build compose file list
            COMPOSE_FILES="-f docker-compose.yml -f deploy/compose/dev/docker-compose.dev.yml"

            # Add GPU overlay if NVIDIA GPU is detected
            add_gpu_overlay

            read -r -a compose_args <<<"$COMPOSE_FILES"
            if ! docker compose "${compose_args[@]}" build; then
                # A build failure used to print "✅ Build complete" and exit 0, because the
                # success line was unconditional. The next `start` then served the PREVIOUS
                # image, so a change simply did not appear — the same class of silent-stale
                # deployment as issue #75, and equally hard to attribute to the build.
                echo "❌ Build FAILED. The previous images are unchanged; do not start and"
                echo "   assume your changes are deployed. Scroll up for the build error."
                exit 1
            fi
            echo "✅ Build complete. Use './opentr.sh start' to start the application."
            ;;

        bench)
            opentr_cmd_bench "$@"
            ;;

        footprint)
            opentr_cmd_footprint "$@"
            ;;

        doctor)
            opentr_cmd_doctor "$@"
            ;;

        help | --help | -h)
            show_help
            ;;

        *)
            echo "❌ Unknown command: $1"
            show_help
            exit 1
            ;;
    esac
}
