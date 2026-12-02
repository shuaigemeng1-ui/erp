pipeline {
    agent any

    options {
        timestamps()
        disableConcurrentBuilds()
        timeout(time: 30, unit: 'MINUTES')
    }

    parameters {
        booleanParam(
            name: 'PUSH_IMAGES',
            defaultValue: false,
            description: 'Build and push immutable backend/frontend images tagged with git commit SHA'
        )
        string(
            name: 'IMAGE_REGISTRY',
            defaultValue: '',
            description: 'Target image registry prefix (e.g. registry.example.com/) used when PUSH_IMAGES=true'
        )
    }

    environment {
        PYTHONDONTWRITEBYTECODE = '1'
        PYTHONUNBUFFERED = '1'
        PIP_DISABLE_PIP_VERSION_CHECK = '1'
    }

    stages {
        stage('Lockfile & Dependency Integrity') {
            steps {
                sh '''
                    set -euo pipefail
                    grep -q -- '--hash=sha256:' backend/requirements.lock
                    grep -q -- '--hash=sha256:' deploy/gateway/ha/requirements.lock
                    python3 -m venv .venv-ci
                    . .venv-ci/bin/activate
                    pip install --require-hashes -r backend/requirements.lock
                    pip install -r backend/requirements-dev.txt
                '''
            }
        }

        stage('Backend Lint & Syntax') {
            steps {
                sh '''
                    set -euo pipefail
                    . .venv-ci/bin/activate
                    (cd backend && ruff check app scripts tests)
                    ruff check --config backend/pyproject.toml gateway agent
                    python3 -m compileall -q backend/app gateway agent
                '''
            }
        }

        stage('Backend Contracts & Tests') {
            steps {
                sh '''
                    set -euo pipefail
                    . .venv-ci/bin/activate
                    python3 backend/scripts/check_module_dag.py
                    python3 backend/scripts/verify_contracts.py
                    python3 backend/scripts/check_openapi_compat.py
                    (cd backend && pytest tests/unit tests/contract -q)
                    (cd agent && pytest tests -q)
                    pytest deploy/scripts/test_check_drill_dump.py deploy/scripts/test_drill_isolation.py deploy/scripts/test_dr_drill_metrics.py -q
                '''
            }
        }

        stage('Frontend Typecheck & Build') {
            steps {
                sh '''
                    set -euo pipefail
                    cd frontend
                    npm ci
                    npm run typecheck
                    npm run build
                    # frontend/package.json currently defines typecheck & build;
                    # run lint/test automatically if eslint or vitest scripts are added later.
                    if node -e "const p=require('./package.json'); process.exit(p.scripts && p.scripts.lint ? 0 : 1)"; then
                        npm run lint
                    fi
                    if node -e "const p=require('./package.json'); process.exit(p.scripts && p.scripts.test ? 0 : 1)"; then
                        npm test
                    fi
                '''
            }
        }

        stage('Deploy Compose & Shell Validation') {
            steps {
                sh '''
                    set -euo pipefail
                    docker compose -f deploy/docker-compose.yml --env-file deploy/.env.example config -q
                    docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.server.yml --env-file deploy/.env.example config -q
                    docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.staging.yml --env-file deploy/.env.staging.example config -q
                    GF_SECURITY_ADMIN_PASSWORD=ci-check-placeholder docker compose -f deploy/observability/docker-compose.observability.yml config -q
                    bash -n deploy/publish.sh deploy/backup.sh deploy/scripts/*.sh deploy/scripts/tenant-onboarding/*.sh agent/install.sh
                    bash deploy/scripts/restore_drill.sh --self-test
                '''
            }
        }

        stage('Build & Push Immutable Images') {
            when {
                expression {
                    params.PUSH_IMAGES == true || params.PUSH_IMAGES?.toString() == 'true' || env.PUSH_IMAGES == 'true'
                }
            }
            steps {
                sh '''
                    set -euo pipefail
                    GIT_SHA="$(git rev-parse HEAD)"
                    REGISTRY_PREFIX="${IMAGE_REGISTRY:-}"
                    if [[ -n "$REGISTRY_PREFIX" && "${REGISTRY_PREFIX}" != */ ]]; then
                        REGISTRY_PREFIX="${REGISTRY_PREFIX}/"
                    fi
                    if [[ -z "$REGISTRY_PREFIX" ]]; then
                        echo "IMAGE_REGISTRY is required when PUSH_IMAGES=true" >&2
                        exit 1
                    fi
                    docker build -t "${REGISTRY_PREFIX}ventasync-backend:${GIT_SHA}" backend
                    docker build -t "${REGISTRY_PREFIX}ventasync-frontend:${GIT_SHA}" frontend
                    docker push "${REGISTRY_PREFIX}ventasync-backend:${GIT_SHA}"
                    docker push "${REGISTRY_PREFIX}ventasync-frontend:${GIT_SHA}"
                '''
            }
        }
    }

    post {
        always {
            sh 'rm -rf .venv-ci'
        }
    }
}
