#!/usr/bin/env bash
# Verify a LeadPulse deployment on Google Cloud, end to end.
#
# Usage: infra/verify-cloud.sh [--with-gemini] [--with-gmail] [--with-voice] [--with-email] [--no-smoke]
#   PROJECT, REGION and PROJECT_NUMBER come from the environment (defaults: the course project).
#
# Everything is read-only except one smoke inquiry and a 5-inquiry load run (tagged, free: the
# deterministic extractor and captured email), stored in Firestore like any other inquiry.
# The smoke inquiry is skipped when it would cost money or send mail:
#   - the worker uses Gemini      -> pass --with-gemini to run it anyway
#   - DELIVERY_MODE is not capture -> pass --with-email to run it anyway
# --with-gmail also checks Gmail push (topic, Gmail's publisher grant, push subscription, secret
# mount, the sync and watch jobs, the watch expiry) and runs one /ops/gmail-sync, which only reads
# the inbox (skipped when DELIVERY_MODE=gmail unless --with-email, since new mail would be answered).
# Nothing here calls Twilio or places a call. Needs gcloud, curl and jq.
# Exit status: 0 when no check failed, 1 otherwise. WARN never fails the run.

set -euo pipefail

PROJECT=${PROJECT:-leadpulse-cu}
REGION=${REGION:-us-central1}
PROJECT_NUMBER=${PROJECT_NUMBER:-825143605547}
PROPERTIES="aspen-court maple-flats pine-court"
TRIGGER_SA="leadpulse-trigger@$PROJECT.iam.gserviceaccount.com"
REPO="$REGION-docker.pkg.dev/$PROJECT/leadpulse/app"
PUBSUB_AGENT="service-$PROJECT_NUMBER@gcp-sa-pubsub.iam.gserviceaccount.com"

WITH_GEMINI=0 WITH_GMAIL=0 WITH_VOICE=0 WITH_EMAIL=0 SMOKE=1
for arg in "$@"; do
  case $arg in
    --with-gemini) WITH_GEMINI=1 ;;
    --with-gmail) WITH_GMAIL=1 ;;
    --with-voice) WITH_VOICE=1 ;;
    --with-email) WITH_EMAIL=1 ;;
    --no-smoke) SMOKE=0 ;;
    -h | --help) sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

# --- helpers ----------------------------------------------------------------------------------

PASSED=0 FAILED=0 WARNED=0
pass() { printf '  PASS  %s\n' "$1"; PASSED=$((PASSED + 1)); }
warn() { printf '  WARN  %s\n' "$1"; [ -z "${2:-}" ] || printf '        hint: %s\n' "$2"; WARNED=$((WARNED + 1)); }
fail() { printf '  FAIL  %s\n' "$1"; [ -z "${2:-}" ] || printf '        fix:  %s\n' "$2"; FAILED=$((FAILED + 1)); }
section() { printf '\n== %s\n' "$1"; }
# check "description" "fix hint" command...   -> PASS if the command succeeds, FAIL otherwise
check() { local what=$1 fix=$2; shift 2; if "$@" >/dev/null 2>&1; then pass "$what"; else fail "$what" "$fix"; fi; }

gc() { gcloud --project "$PROJECT" --quiet "$@"; }
# Does this IAM policy JSON grant ROLE to MEMBER?
has_binding() { jq -e --arg r "$2" --arg m "$3" 'any(.bindings[]?; .role == $r and any(.members[]; . == $m))' <<<"$1" >/dev/null; }
# Value of an env var in a Cloud Run service JSON ("" when unset or empty).
env_of() { jq -r --arg n "$2" '[.spec.template.spec.containers[0].env[]? | select(.name == $n)][0] | if . == null then "" else (.value // (if .valueFrom then "<secret>" else "" end)) end' <<<"$1"; }
# All URLs of a Cloud Run service (the hash URL and the project-number URL), one per line.
urls_of() { jq -r '[.status.url] + ((.metadata.annotations["run.googleapis.com/urls"] // "[]") | fromjson) | unique | .[]' <<<"$1"; }
is_one_of() { grep -qxF -- "$1" <<<"$2"; }
# Does a Cloud Run service scale on demand? Manual scaling (`--scaling=N`, Cloud Run's way to
# pause a service: at 0 every request gets "503 Service is disabled") or a max of 0 means no.
autoscales() {
  jq -e '(.metadata.annotations["run.googleapis.com/scalingMode"] // "automatic") != "manual"
    and (.metadata.annotations["autoscaling.knative.dev/maxScale"] // "1") != "0"
    and (.spec.template.metadata.annotations["autoscaling.knative.dev/maxScale"] // "1") != "0"' <<<"$1" >/dev/null
}
check_scaling() {
  local name=$1 json=$2 manual
  manual=$(jq -r '.metadata.annotations["run.googleapis.com/manualInstanceCount"] // ""' <<<"$json")
  if autoscales "$json"; then
    pass "$name scales automatically"
  elif [ -n "$manual" ]; then
    fail "$name uses manual scaling with $manual instance(s); at 0 it answers 503 Service is disabled" \
      "gcloud run services update $name --region $REGION --scaling=auto"
  else
    fail "$name has max instances 0" "gcloud run services update $name --region $REGION --max-instances=2"
  fi
}
http_code() { curl -s -o /dev/null -w '%{http_code}' --max-time 20 "$@"; }

for tool in gcloud curl jq; do
  command -v "$tool" >/dev/null || { echo "missing required tool: $tool" >&2; exit 2; }
done

echo "LeadPulse cloud verification: project $PROJECT, region $REGION"

# --- 1. account and project -------------------------------------------------------------------
# A FAIL here usually means `gcloud auth login` was not run, or PROJECT points somewhere else.
section "Account and project"
ACCOUNT=$(gcloud auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null | head -1)
if [ -n "$ACCOUNT" ]; then pass "signed in as $ACCOUNT"; else fail "no active gcloud account" "gcloud auth login"; exit 1; fi
NUMBER=$(gc projects describe "$PROJECT" --format='value(projectNumber)' 2>/dev/null || true)
if [ "$NUMBER" = "$PROJECT_NUMBER" ]; then
  pass "project $PROJECT has number $NUMBER"
else
  fail "project $PROJECT number is '${NUMBER:-unreadable}', expected $PROJECT_NUMBER" "set PROJECT and PROJECT_NUMBER, or check access"
  exit 1
fi

# --- 2. APIs ----------------------------------------------------------------------------------
# A missing API makes every later call for that product fail. Fix: gcloud services enable <api>.
section "APIs"
ENABLED=$(gc services list --enabled --format='value(config.name)')
for api in artifactregistry cloudbuild run firestore pubsub storage iam cloudscheduler logging aiplatform secretmanager; do
  check "$api.googleapis.com enabled" "gcloud services enable $api.googleapis.com" is_one_of "$api.googleapis.com" "$ENABLED"
done

# --- 3. Cloud Run services and the image ------------------------------------------------------
# Not Ready, or a latest revision that is not serving, means the last deploy failed; read
# `gcloud run revisions describe <rev>` or the service logs. A 200 without a token means someone
# granted allUsers on a private service.
section "Cloud Run"
API_JSON=$(gc run services describe leadpulse-api --region "$REGION" --format=json 2>/dev/null || echo '{}')
WORKER_JSON=$(gc run services describe leadpulse-worker --region "$REGION" --format=json 2>/dev/null || echo '{}')
API_URL=$(jq -r '.status.url // ""' <<<"$API_JSON")
WORKER_URL=$(jq -r '.status.url // ""' <<<"$WORKER_JSON")

for svc in api worker; do
  if [ "$svc" = api ]; then json=$API_JSON url=$API_URL; else json=$WORKER_JSON url=$WORKER_URL; fi
  name=leadpulse-$svc
  if [ -z "$url" ]; then fail "$name does not exist" "deploy it (manual-setup.md step 7)"; continue; fi
  check "$name is Ready" "gcloud run services describe $name --region $REGION" \
    jq -e 'any(.status.conditions[]; .type == "Ready" and .status == "True")' <<<"$json"
  check_scaling "$name" "$json"
  check "$name serves its latest revision with 100% of traffic" "gcloud run services update-traffic $name --to-latest --region $REGION" \
    jq -e '.status.latestReadyRevisionName == .status.latestCreatedRevisionName and any(.status.traffic[]; .latestRevision == true and .percent == 100)' <<<"$json"
  ingress=$(jq -r '.metadata.annotations["run.googleapis.com/ingress"] // "all"' <<<"$json")
  if [ "$ingress" = all ]; then pass "$name ingress is 'all' (Pub/Sub and Scheduler reach it over the internet)"; else warn "$name ingress is '$ingress'" "push and scheduler calls need ingress 'all'"; fi

  policy=$(gc run services get-iam-policy "$name" --region "$REGION" --format=json)
  if jq -e 'any(.bindings[]?; any(.members[]; . == "allUsers" or . == "allAuthenticatedUsers"))' <<<"$policy" >/dev/null; then
    fail "$name is public (allUsers invoker)" "gcloud run services remove-iam-policy-binding $name --region $REGION --member=allUsers --role=roles/run.invoker"
  else
    pass "$name is private"
  fi
  check "leadpulse-trigger may invoke $name" \
    "gcloud run services add-iam-policy-binding $name --region $REGION --member=serviceAccount:$TRIGGER_SA --role=roles/run.invoker" \
    has_binding "$policy" roles/run.invoker "serviceAccount:$TRIGGER_SA"
  code=$(http_code "$url/health")
  if [ "$code" = 403 ]; then pass "$name rejects an unauthenticated request (403)"
  elif [ "$code" = 503 ] && ! autoscales "$json"; then fail "$name answered 503: it is scaled to nothing (see above)" "gcloud run services update $name --region $REGION --scaling=auto"
  else fail "$name answered $code without a token, expected 403" "remove allUsers/allAuthenticatedUsers invokers"; fi

  missing=""
  for var in PROFILE TASK_TOPIC HANDBOOK_BUCKET HANDBOOK_PREFIX GOOGLE_CLOUD_PROJECT; do
    [ -n "$(env_of "$json" "$var")" ] || missing="$missing $var"
  done
  if [ -z "$missing" ]; then pass "$name has PROFILE, TASK_TOPIC, HANDBOOK_BUCKET, HANDBOOK_PREFIX"; else fail "$name is missing env:$missing" "redeploy with the env file from step 7"; fi
  if [ "$(env_of "$json" PROFILE)" = gcp ]; then pass "$name PROFILE=gcp"; else fail "$name PROFILE is '$(env_of "$json" PROFILE)'" "PROFILE must be gcp in the cloud"; fi
  if [ "$(env_of "$json" ROLE)" = "$svc" ]; then pass "$name ROLE=$svc"; else fail "$name ROLE is '$(env_of "$json" ROLE)'" "ROLE decides which routes the image serves"; fi
done

# One request at a time per worker instance: a claim holds a CPU-bound retrieval, and
# max-instances is what bounds parallel work.
if [ -n "$WORKER_URL" ]; then
  conc=$(jq -r '.spec.template.spec.containerConcurrency // 0' <<<"$WORKER_JSON")
  if [ "$conc" = 1 ]; then pass "leadpulse-worker concurrency is 1"; else warn "leadpulse-worker concurrency is $conc" "deploy with --concurrency=1"; fi
fi
PREFIX=$(env_of "$WORKER_JSON" HANDBOOK_PREFIX)
BUCKET=$(env_of "$WORKER_JSON" HANDBOOK_BUCKET)
if [ -n "$API_URL" ] && [ "$(env_of "$API_JSON" HANDBOOK_PREFIX)" != "$PREFIX" ]; then
  fail "api and worker use different HANDBOOK_PREFIX values" "deploy both with the same prefix"
fi

# The image: both services should run the same digest, and ideally the one built from HEAD.
# A WARN on HEAD only means the deployed build is older or newer than your checkout.
API_IMAGE=$(jq -r '.spec.template.spec.containers[0].image // ""' <<<"$API_JSON")
WORKER_IMAGE=$(jq -r '.spec.template.spec.containers[0].image // ""' <<<"$WORKER_JSON")
DIGEST=${WORKER_IMAGE##*@}
if [ -n "$WORKER_IMAGE" ] && [ "$API_IMAGE" = "$WORKER_IMAGE" ]; then pass "api and worker run the same image ($DIGEST)"; else fail "api and worker run different images" "deploy both with the same \$IMAGE"; fi
case $WORKER_IMAGE in *@sha256:*) pass "deployed by digest, not by tag" ;; *) warn "worker image is a tag: $WORKER_IMAGE" "deploy by digest so a push cannot change what runs" ;; esac
check "image $DIGEST exists in Artifact Registry" "rebuild and push (step 2)" \
  gc artifacts docker images describe "$REPO@$DIGEST"
HEAD=$(git -C "$(dirname "$0")/.." rev-parse --short HEAD 2>/dev/null || true)
if [ -n "$HEAD" ]; then
  HEAD_DIGEST=$(gc artifacts docker images describe "$REPO:$HEAD" --format='value(image_summary.digest)' 2>/dev/null || true)
  if [ -z "$HEAD_DIGEST" ]; then
    warn "no image tagged with local HEAD $HEAD" "build and push from HEAD (step 2) if you meant to deploy it"
  elif [ "$HEAD_DIGEST" = "$DIGEST" ]; then
    pass "running image is the one built from HEAD $HEAD"
  else
    warn "image for HEAD $HEAD is $HEAD_DIGEST, but $DIGEST is running" "redeploy api and worker with the HEAD digest"
  fi
fi

# --- 4. service accounts and IAM --------------------------------------------------------------
# Missing roles show up later as 403/PermissionDenied in the service logs. Each FAIL prints the
# grant that fixes it.
section "Service accounts and IAM"
SAS=$(gc iam service-accounts list --format='value(email)')
for role in api worker trigger; do
  check "service account leadpulse-$role exists" "gcloud iam service-accounts create leadpulse-$role" \
    is_one_of "leadpulse-$role@$PROJECT.iam.gserviceaccount.com" "$SAS"
done
PROJECT_POLICY=$(gc projects get-iam-policy "$PROJECT" --format=json)
BUCKET_POLICY=$(gcloud storage buckets get-iam-policy "gs://$BUCKET" --format=json 2>/dev/null || echo '{}')
for role in api worker; do
  sa="serviceAccount:leadpulse-$role@$PROJECT.iam.gserviceaccount.com"
  check "leadpulse-$role has roles/datastore.user (Firestore)" \
    "gcloud projects add-iam-policy-binding $PROJECT --member=$sa --role=roles/datastore.user --condition=None" \
    has_binding "$PROJECT_POLICY" roles/datastore.user "$sa"
  check "leadpulse-$role can read the packet bucket" \
    "gcloud storage buckets add-iam-policy-binding gs://$BUCKET --member=$sa --role=roles/storage.objectViewer" \
    has_binding "$BUCKET_POLICY" roles/storage.objectViewer "$sa"
done
TASKS_POLICY=$(gc pubsub topics get-iam-policy leadpulse-tasks --format=json 2>/dev/null || echo '{}')
check "leadpulse-api may publish to leadpulse-tasks" \
  "gcloud pubsub topics add-iam-policy-binding leadpulse-tasks --member=serviceAccount:leadpulse-api@$PROJECT.iam.gserviceaccount.com --role=roles/pubsub.publisher" \
  has_binding "$TASKS_POLICY" roles/pubsub.publisher "serviceAccount:leadpulse-api@$PROJECT.iam.gserviceaccount.com"
TRIGGER_POLICY=$(gc iam service-accounts get-iam-policy "$TRIGGER_SA" --format=json 2>/dev/null || echo '{}')
check "Pub/Sub's service agent can mint OIDC tokens as leadpulse-trigger" \
  "gcloud iam service-accounts add-iam-policy-binding $TRIGGER_SA --member=serviceAccount:$PUBSUB_AGENT --role=roles/iam.serviceAccountTokenCreator" \
  has_binding "$TRIGGER_POLICY" roles/iam.serviceAccountTokenCreator "serviceAccount:$PUBSUB_AGENT"
DEAD_POLICY=$(gc pubsub topics get-iam-policy leadpulse-dead --format=json 2>/dev/null || echo '{}')
check "Pub/Sub's service agent may publish dead letters" \
  "gcloud pubsub topics add-iam-policy-binding leadpulse-dead --member=serviceAccount:$PUBSUB_AGENT --role=roles/pubsub.publisher" \
  has_binding "$DEAD_POLICY" roles/pubsub.publisher "serviceAccount:$PUBSUB_AGENT"
SUB_POLICY=$(gc pubsub subscriptions get-iam-policy leadpulse-worker --format=json 2>/dev/null || echo '{}')
check "Pub/Sub's service agent may forward from leadpulse-worker" \
  "gcloud pubsub subscriptions add-iam-policy-binding leadpulse-worker --member=serviceAccount:$PUBSUB_AGENT --role=roles/pubsub.subscriber" \
  has_binding "$SUB_POLICY" roles/pubsub.subscriber "serviceAccount:$PUBSUB_AGENT"
LLM=$(env_of "$WORKER_JSON" LLM_BACKEND)
if [ "$LLM" = gemini ]; then
  check "leadpulse-worker has roles/aiplatform.user (LLM_BACKEND=gemini)" \
    "gcloud projects add-iam-policy-binding $PROJECT --member=serviceAccount:leadpulse-worker@$PROJECT.iam.gserviceaccount.com --role=roles/aiplatform.user --condition=None" \
    has_binding "$PROJECT_POLICY" roles/aiplatform.user "serviceAccount:leadpulse-worker@$PROJECT.iam.gserviceaccount.com"
fi

# --- 5. lease packets -------------------------------------------------------------------------
# Missing files mean the upload went to another prefix, or HANDBOOK_PREFIX is stale.
section "Lease packets in Cloud Storage"
OBJECTS=$(gcloud storage ls --recursive "gs://$BUCKET/$PREFIX/" 2>/dev/null || true)
for prop in $PROPERTIES; do
  manifest=$(grep -c "/$PREFIX/$prop/manifest.json\$" <<<"$OBJECTS" || true)
  pdfs=$(grep -c "/$PREFIX/$prop/.*\.pdf\$" <<<"$OBJECTS" || true)
  if [ "$manifest" = 1 ] && [ "$pdfs" -ge 1 ]; then
    pass "$prop: manifest.json and $pdfs PDFs under gs://$BUCKET/$PREFIX/"
  else
    fail "$prop: manifest=$manifest pdfs=$pdfs under gs://$BUCKET/$PREFIX/" "upload src/leadpulse/packets/* to that prefix (step 3)"
  fi
done

# --- 6. Firestore -----------------------------------------------------------------------------
# Datastore mode or a missing database makes every intake request fail with 500.
section "Firestore"
FS_TYPE=$(gc firestore databases describe --database='(default)' --format='value(type)' 2>/dev/null || true)
if [ "$FS_TYPE" = FIRESTORE_NATIVE ]; then pass "(default) database in Native mode"; else fail "(default) database type is '${FS_TYPE:-missing}'" "create it in Native mode (step 4)"; fi

# --- 7. Pub/Sub -------------------------------------------------------------------------------
# A wrong endpoint or audience leaves inquiries in RECEIVED and worker logs full of 403s.
# Update with: gcloud pubsub subscriptions update leadpulse-worker --push-endpoint=... (step 8).
section "Pub/Sub"
TOPICS=$(gc pubsub topics list --format='value(name)')
for t in leadpulse-tasks leadpulse-dead; do
  check "topic $t exists" "gcloud pubsub topics create $t" is_one_of "projects/$PROJECT/topics/$t" "$TOPICS"
done
SUB=$(gc pubsub subscriptions describe leadpulse-worker --format=json 2>/dev/null || echo '{}')
WORKER_URLS=$(urls_of "$WORKER_JSON")
endpoint=$(jq -r '.pushConfig.pushEndpoint // ""' <<<"$SUB")
audience=$(jq -r '.pushConfig.oidcToken.audience // ""' <<<"$SUB")
check "push endpoint is <worker URL>/tasks ($endpoint)" "update --push-endpoint=$WORKER_URL/tasks" is_one_of "${endpoint%/tasks}" "$WORKER_URLS"
check "push uses OIDC as leadpulse-trigger" "update --push-auth-service-account=$TRIGGER_SA" \
  test "$(jq -r '.pushConfig.oidcToken.serviceAccountEmail // ""' <<<"$SUB")" = "$TRIGGER_SA"
check "OIDC audience is the worker URL" "update --push-auth-token-audience=$WORKER_URL" is_one_of "$audience" "$WORKER_URLS"
ack=$(jq -r '.ackDeadlineSeconds // 0' <<<"$SUB")
if [ "$ack" -gt 100 ]; then pass "ack deadline ${ack}s is longer than the worker's 100s timeout"; else warn "ack deadline ${ack}s is not longer than the 100s request timeout" "update --ack-deadline=110"; fi
check "dead-letter topic is leadpulse-dead" "update --dead-letter-topic=leadpulse-dead" \
  test "$(jq -r '.deadLetterPolicy.deadLetterTopic // ""' <<<"$SUB")" = "projects/$PROJECT/topics/leadpulse-dead"
attempts=$(jq -r '.deadLetterPolicy.maxDeliveryAttempts // 0' <<<"$SUB")
if [ "$attempts" = 10 ]; then pass "max delivery attempts is 10"; else warn "max delivery attempts is $attempts" "Terraform uses 10"; fi
check "subscription leadpulse-inspect exists on leadpulse-dead" "gcloud pubsub subscriptions create leadpulse-inspect --topic=leadpulse-dead" \
  test "$(gc pubsub subscriptions describe leadpulse-inspect --format='value(topic)' 2>/dev/null)" = "projects/$PROJECT/topics/leadpulse-dead"

# --- 8. Cloud Scheduler -----------------------------------------------------------------------
# A non-OK last attempt is usually a 403 (OIDC account, audience or invoker role) or an old URL.
section "Cloud Scheduler"
JOB=$(gc scheduler jobs describe leadpulse-sweep --location "$REGION" --format=json 2>/dev/null || echo '{}')
API_URLS=$(urls_of "$API_JSON")
check "leadpulse-sweep is ENABLED" "gcloud scheduler jobs resume leadpulse-sweep --location $REGION" test "$(jq -r '.state // ""' <<<"$JOB")" = ENABLED
job_uri=$(jq -r '.httpTarget.uri // ""' <<<"$JOB")
check "it POSTs to <api URL>/ops/sweep ($job_uri)" "gcloud scheduler jobs update http leadpulse-sweep --uri=$API_URL/ops/sweep" \
  is_one_of "${job_uri%/ops/sweep}" "$API_URLS"
check "it authenticates with OIDC as leadpulse-trigger" "update --oidc-service-account-email=$TRIGGER_SA" \
  test "$(jq -r '.httpTarget.oidcToken.serviceAccountEmail // ""' <<<"$JOB")" = "$TRIGGER_SA"
code=$(jq -r '.status.code // 0' <<<"$JOB")
last=$(jq -r '.lastAttemptTime // "never"' <<<"$JOB")
if [ "$code" = 0 ] && [ "$last" != never ]; then pass "last attempt OK at $last"; else fail "last attempt at $last returned code $code" "gcloud logging read 'resource.type=cloud_scheduler_job' --limit=5"; fi

# --- 9. the API through an identity token -----------------------------------------------------
# 403 here means your account is not an invoker on leadpulse-api (step 7, OPERATOR).
section "API health"
TOKEN=$(gcloud auth print-identity-token 2>/dev/null || true)
api() { curl -s --max-time 30 -H "Authorization: Bearer $TOKEN" "$@"; }
HEALTH_CODE=$(api -o /dev/null -w '%{http_code}' "$API_URL/health" || echo 000)
HEALTH=$(api "$API_URL/health" || true)
API_UP=0
if jq -e '.status == "ok"' <<<"$HEALTH" >/dev/null 2>&1; then
  API_UP=1
  pass "GET /health ok (git_sha $(jq -r .git_sha <<<"$HEALTH"))"
else
  case $HEALTH_CODE in
    401 | 403) fix="grant yourself roles/run.invoker on leadpulse-api" ;;
    5??) fix="the API is failing, not your access. Right after a scaling or image change, wait a minute and rerun; otherwise read: gcloud run services logs read leadpulse-api --region $REGION --limit=50" ;;
    000) fix="no answer within 30 s: check the network, then the service logs" ;;
    *) fix="gcloud run services logs read leadpulse-api --region $REGION --limit=50" ;;
  esac
  fail "GET /health answered $HEALTH_CODE: $(tr -s '[:space:]' ' ' <<<"${HEALTH:0:200}" | sed 's/<[^>]*>//g' | cut -c1-80)" "$fix"
fi
STATUS=$(api "$API_URL/api/status" || true)
overall=$(jq -r '.overall // "unreadable"' <<<"$STATUS" 2>/dev/null || echo unreadable)
case $overall in
  operational) pass "GET /api/status overall: operational" ;;
  unreadable)
    if [ "$API_UP" = 1 ]; then fail "GET /api/status did not return JSON" "gcloud run services logs read leadpulse-api --region $REGION --limit=50"
    else warn "GET /api/status skipped: the API did not answer /health"; fi ;;
  *) warn "GET /api/status overall: $overall" "open the console's Status page for the failing probe" ;;
esac

# --- 10. end-to-end smoke inquiry -------------------------------------------------------------
# Exercises intake -> Firestore -> Pub/Sub push -> worker -> retrieval from the bucket -> delivery
# records. A timeout usually means the push is failing (see section 7) or the worker cannot read
# the packets (section 5); read: gcloud run services logs read leadpulse-worker --region $REGION
section "Smoke inquiry"
DELIVERY=$(env_of "$WORKER_JSON" DELIVERY_MODE)
if [ "$SMOKE" = 0 ]; then
  warn "skipped (--no-smoke)"
elif [ "$LLM" = gemini ] && [ "$WITH_GEMINI" = 0 ]; then
  warn "skipped: the worker uses LLM_BACKEND=gemini, so it would spend Vertex AI credits" "rerun with --with-gemini to allow one call"
elif [ "$DELIVERY" != capture ] && [ "$WITH_EMAIL" = 0 ]; then
  warn "skipped: DELIVERY_MODE=$DELIVERY would send real email" "rerun with --with-email to allow it"
else
  KEY="verify-$(date +%s)-$RANDOM"
  BODY='{"property_id":"aspen-court","reply_to":"verify@example.test","message":"Can I bring my indoor cat? Would the owner consider a lower rent?"}'
  post() { api -X POST "$API_URL/api/inquiries" -H 'Content-Type: application/json' -H "Idempotency-Key: $KEY" -d "$BODY"; }
  START=$(date +%s)
  FIRST=$(post || true)
  ID=$(jq -r '.id // ""' <<<"$FIRST" 2>/dev/null || true)
  if [ -z "$ID" ]; then
    fail "POST /api/inquiries failed: ${FIRST:0:160}" "check leadpulse-api logs"
  else
    pass "accepted inquiry $ID (Idempotency-Key $KEY)"
    ROW='{}' state=""
    while [ $(($(date +%s) - START)) -lt 90 ]; do
      ROW=$(api "$API_URL/api/inquiries/$ID" || echo '{}')
      state=$(jq -r '.state // ""' <<<"$ROW" 2>/dev/null || true)
      case $state in ANSWERED | ESCALATED | FAILED | REVIEW) break ;; esac
      sleep 2
    done
    if [ "$state" = ESCALATED ]; then
      pass "reached ESCALATED in $(($(date +%s) - START))s"
    else
      fail "state is '${state:-unknown}' after $(($(date +%s) - START))s, expected ESCALATED" "gcloud run services logs read leadpulse-worker --region $REGION"
    fi
    check "cat answer cites Aspen Court Residential Lease, p. 3, §14" "inspect .result.answers of $ID" \
      jq -e 'any(.result.answers[]?; (.citation // "") | startswith("Aspen Court Residential Lease, p. 3, §14"))' <<<"$ROW"
    check "rent question is flagged for the manager" "inspect .result.review of $ID" \
      jq -e 'any(.result.review[]?; test("rent"; "i"))' <<<"$ROW"
    check "both delivery records exist" "inspect .deliveries of $ID" \
      jq -e '.deliveries.prospect.status and .deliveries.manager.status' <<<"$ROW"
    jq -r '"        timings: accept→publish \(((.dispatched // .created) - .created) * 1000 | floor) ms, publish→claim \(((.claimed // 0) - (.dispatched // .created)) * 1000 | floor) ms, claim→done \(((.completed // 0) - (.claimed // 0)) * 1000 | floor) ms, total \(((.completed // 0) - .created) * 1000 | floor) ms"' <<<"$ROW" 2>/dev/null || true

    SECOND=$(post || true)
    check "replaying the same Idempotency-Key returns the same inquiry" "see the idempotency notes in docs/architecture.md" \
      test "$(jq -r '.id // ""' <<<"$SECOND")" = "$ID"
    sleep 3
    AFTER=$(api "$API_URL/api/inquiries/$ID" || echo '{}')
    check "the replay started no new work (generation and completion unchanged)" "a replay must not republish" \
      test "$(jq -c '[.generation, .completed, .state]' <<<"$AFTER")" = "$(jq -c '[.generation, .completed, .state]' <<<"$ROW")"
  fi
fi

# --- 10b. load test panel ---------------------------------------------------------------------
# A small tagged run, as the console's Load test page sends it. Load inquiries always use the
# deterministic extractor and only capture their email, so this costs no model calls and sends no
# mail, but only on an image that has the load test (older workers would treat them as normal).
section "Load test"
CONFIG=$(api "$API_URL/api/config" || echo '{}')
if [ "$API_UP" = 0 ]; then
  warn "skipped: the API did not answer /health (see API health above)"
elif ! jq -e '.load.max' <<<"$CONFIG" >/dev/null 2>&1; then
  fail "GET /api/config has no load settings: the api runs an image from before the load test" "redeploy api and worker with the current image (Updating to a new image)"
elif [ "$SMOKE" = 0 ]; then
  pass "load test enabled (up to $(jq -r .load.max <<<"$CONFIG") inquiries a run)"
  warn "load run skipped (--no-smoke)"
elif [ "$API_IMAGE" != "$WORKER_IMAGE" ]; then
  pass "load test enabled (up to $(jq -r .load.max <<<"$CONFIG") inquiries a run)"
  warn "load run skipped: api and worker run different images" "deploy both with the same \$IMAGE"
else
  pass "load test enabled (up to $(jq -r .load.max <<<"$CONFIG") inquiries a run)"
  RUN="v$(date +%s)"
  for n in 0 1 2 3 4; do
    api -X POST "$API_URL/api/inquiries" -H 'Content-Type: application/json' -H "Idempotency-Key: load-$RUN-$n" \
      -d "{\"property_id\":\"maple-flats\",\"reply_to\":\"load-$RUN-$n@example.test\",\"message\":\"How much is parking?\",\"load_run\":\"$RUN\"}" >/dev/null || true
  done
  START=$(date +%s) LOAD='{}'
  while [ $(($(date +%s) - START)) -lt 60 ]; do
    LOAD=$(api "$API_URL/api/load/$RUN" || echo '{}')
    [ "$(jq -r '.completed // 0' <<<"$LOAD" 2>/dev/null)" = 5 ] && break
    sleep 2
  done
  if [ "$(jq -r '.completed // 0' <<<"$LOAD" 2>/dev/null)" = 5 ]; then
    pass "load run $RUN: 5/5 completed, $(jq -r '"p50 \(.e2e_ms.p50 | floor) ms, p95 \(.e2e_ms.p95 | floor) ms"' <<<"$LOAD")"
  else
    fail "load run $RUN: $(jq -r '.completed // 0' <<<"$LOAD" 2>/dev/null)/5 completed after 60s" "gcloud run services logs read leadpulse-worker --region $REGION"
  fi
  INBOX=$(api "$API_URL/api/inquiries?hide_load=true" || echo null)
  # shellcheck disable=SC2016 # $r is a jq variable
  check "load inquiries are hidden from the inbox by default" "redeploy the api with the current image" \
    jq -e --arg r "$RUN" 'all(.[]; .input.load_run != $r)' <<<"$INBOX"
fi

# --- 11. dead letters -------------------------------------------------------------------------
# Messages here failed 10 deliveries. Read them with:
#   gcloud pubsub subscriptions pull leadpulse-inspect --limit=5
section "Dead letters"
NOW=$(date -u +%Y-%m-%dT%H:%M:%SZ)
FROM=$(date -u -v-15M +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -d '15 minutes ago' +%Y-%m-%dT%H:%M:%SZ)
BACKLOG=$(curl -s -G --max-time 20 -H "Authorization: Bearer $(gcloud auth print-access-token)" \
  "https://monitoring.googleapis.com/v3/projects/$PROJECT/timeSeries" \
  --data-urlencode 'filter=metric.type="pubsub.googleapis.com/subscription/num_undelivered_messages" AND resource.labels.subscription_id="leadpulse-inspect"' \
  --data-urlencode "interval.startTime=$FROM" --data-urlencode "interval.endTime=$NOW" \
  | jq -r '.timeSeries[0].points[0].value.int64Value // "unknown"' 2>/dev/null || echo unknown)
case $BACKLOG in
  0) pass "leadpulse-inspect backlog is 0" ;;
  unknown) warn "could not read the leadpulse-inspect backlog from Cloud Monitoring" "gcloud pubsub subscriptions pull leadpulse-inspect --limit=5" ;;
  *) warn "leadpulse-inspect holds $BACKLOG dead letters" "gcloud pubsub subscriptions pull leadpulse-inspect --limit=5" ;;
esac

# --- 12. optional: Gmail intake --------------------------------------------------------------
# Push needs four things in a row: Gmail may publish to the topic (gmail-api-push grant), the push
# subscription reaches the API with an OIDC token, the API can read the inbox (the secret), and a
# watch that has not expired. A missing piece leaves only the 5-minute poll.
if [ "$WITH_GMAIL" = 1 ]; then
  section "Gmail intake (optional)"
  GMAIL_PUSHER="serviceAccount:gmail-api-push@system.gserviceaccount.com"
  check "gmail.googleapis.com enabled" "gcloud services enable gmail.googleapis.com" is_one_of gmail.googleapis.com "$ENABLED"
  check "topic leadpulse-gmail-events exists" "gcloud pubsub topics create leadpulse-gmail-events" \
    is_one_of "projects/$PROJECT/topics/leadpulse-gmail-events" "$TOPICS"
  EVENTS_POLICY=$(gc pubsub topics get-iam-policy leadpulse-gmail-events --format=json 2>/dev/null || echo '{}')
  check "Gmail may publish to it (gmail-api-push@system.gserviceaccount.com)" \
    "gcloud pubsub topics add-iam-policy-binding leadpulse-gmail-events --member=$GMAIL_PUSHER --role=roles/pubsub.publisher" \
    has_binding "$EVENTS_POLICY" roles/pubsub.publisher "$GMAIL_PUSHER"
  GSUB=$(gc pubsub subscriptions describe leadpulse-gmail-push --format=json 2>/dev/null || echo '{}')
  gendpoint=$(jq -r '.pushConfig.pushEndpoint // ""' <<<"$GSUB")
  check "leadpulse-gmail-push pushes to <api URL>/gmail/push ($gendpoint)" "see manual-setup.md, Gmail push" \
    is_one_of "${gendpoint%/gmail/push}" "$API_URLS"
  check "it uses OIDC as leadpulse-trigger with the API URL as audience" "update --push-auth-service-account / --push-auth-token-audience" \
    is_one_of "$(jq -r '.pushConfig.oidcToken.audience // ""' <<<"$GSUB")" "$API_URLS"
  check "it dead-letters to leadpulse-dead" "update --dead-letter-topic=leadpulse-dead" \
    test "$(jq -r '.deadLetterPolicy.deadLetterTopic // ""' <<<"$GSUB")" = "projects/$PROJECT/topics/leadpulse-dead"
  check "secret gmail-authorized exists" "create it from authorized.json" gc secrets describe gmail-authorized
  for svc in api worker; do
    if [ "$svc" = api ]; then json=$API_JSON; else json=$WORKER_JSON; fi
    check "leadpulse-$svc mounts the secret at /secrets/gmail" "--update-secrets=/secrets/gmail/authorized.json=gmail-authorized:latest" \
      jq -e 'any(.spec.template.spec.containers[0].volumeMounts[]?; .mountPath == "/secrets/gmail")' <<<"$json"
    check "leadpulse-$svc GMAIL_CREDENTIALS_FILE=/secrets/gmail/authorized.json" "--update-env-vars=GMAIL_CREDENTIALS_FILE=/secrets/gmail/authorized.json" \
      test "$(env_of "$json" GMAIL_CREDENTIALS_FILE)" = /secrets/gmail/authorized.json
  done
  for job in leadpulse-gmail-sync leadpulse-gmail-watch; do
    JJSON=$(gc scheduler jobs describe "$job" --location "$REGION" --format=json 2>/dev/null || echo '{}')
    check "$job is ENABLED" "create it (manual-setup.md, Gmail push)" test "$(jq -r '.state // ""' <<<"$JJSON")" = ENABLED
    if [ "$(jq -r '.lastAttemptTime // ""' <<<"$JJSON")" = "" ]; then
      :
    elif [ "$(jq -r '.status.code // 0' <<<"$JJSON")" = 0 ]; then
      pass "$job last attempt OK"
    else
      warn "$job last attempt failed" "gcloud logging read 'resource.type=cloud_scheduler_job' --limit=5"
    fi
  done
  GSTATUS=$(jq -r '[.groups[].services[] | select(.id == "gmail")][0] | "\(.state)|\(.detail)"' <<<"$STATUS" 2>/dev/null || echo "|")
  case $GSTATUS in
    operational\|*) pass "Status page: ${GSTATUS#*|}" ;;
    *) fail "Status page Gmail row: ${GSTATUS:-missing}" "POST /ops/gmail-watch once, and check the secret mount" ;;
  esac
  case $GSTATUS in *"last event none yet"*) warn "no push received yet" "send a test email to the inbox, then rerun" ;; esac
  if [ "$(env_of "$API_JSON" DELIVERY_MODE)" = gmail ] && [ "$WITH_EMAIL" = 0 ]; then
    warn "skipped /ops/gmail-sync: DELIVERY_MODE=gmail would answer any new mail" "rerun with --with-email"
  else
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 90 -X POST -H "Authorization: Bearer $TOKEN" "$API_URL/ops/gmail-sync")
    if [ "$code" = 200 ]; then pass "POST /ops/gmail-sync returned 200"; else fail "POST /ops/gmail-sync returned $code" "gcloud run services logs read leadpulse-api --region $REGION"; fi
  fi
fi

# --- 13. optional: voice ----------------------------------------------------------------------
# Never places a call. A FAIL on VOICE_BASE_URL breaks Twilio's signature check (every webhook
# gets 403); a missing allUsers binding makes Twilio's webhooks fail before they reach the app.
if [ "$WITH_VOICE" = 1 ]; then
  section "Voice (optional)"
  VOICE_JSON=$(gc run services describe leadpulse-voice --region "$REGION" --format=json 2>/dev/null || echo '{}')
  VOICE_URLS=$(urls_of "$VOICE_JSON" 2>/dev/null || true)
  if [ -z "$(jq -r '.status.url // ""' <<<"$VOICE_JSON")" ]; then
    fail "leadpulse-voice does not exist" "deploy it (manual-setup.md step 11)"
  else
    check "leadpulse-voice is Ready" "gcloud run services describe leadpulse-voice --region $REGION" \
      jq -e 'any(.status.conditions[]; .type == "Ready" and .status == "True")' <<<"$VOICE_JSON"
    check_scaling leadpulse-voice "$VOICE_JSON"
    VPOLICY=$(gc run services get-iam-policy leadpulse-voice --region "$REGION" --format=json)
    check "leadpulse-voice has an allUsers invoker (Twilio cannot sign in)" \
      "gcloud run services add-iam-policy-binding leadpulse-voice --region $REGION --member=allUsers --role=roles/run.invoker" \
      has_binding "$VPOLICY" roles/run.invoker allUsers
    base=$(env_of "$VOICE_JSON" VOICE_BASE_URL)
    check "VOICE_BASE_URL ($base) is one of the voice service's URLs" "set VOICE_BASE_URL to the service URL, no trailing slash" is_one_of "$base" "$VOICE_URLS"
    check "an unsigned webhook is rejected (403)" "the voice service must verify X-Twilio-Signature" \
      test "$(http_code -X POST "$base/voice/status?id=verify-cloud")" = 403
    check "VOICE_MODE=twilio on leadpulse-voice" "redeploy with VOICE_MODE=twilio" test "$(env_of "$VOICE_JSON" VOICE_MODE)" = twilio
    # The call agent answers from the same packets as the email reply.
    vprefix=$(env_of "$VOICE_JSON" HANDBOOK_PREFIX)
    check "voice and worker use the same HANDBOOK_PREFIX (${vprefix:-empty})" \
      "redeploy leadpulse-voice with HANDBOOK_PREFIX=$PREFIX (manual-setup.md, Live phone call)" \
      test -n "$vprefix" -a "$vprefix" = "$PREFIX"
  fi
  check "secret twilio-auth-token exists" "create it (step 11.3)" gc secrets describe twilio-auth-token
  for var in TWILIO_ACCOUNT_SID TWILIO_FROM_NUMBER TWILIO_AUTH_TOKEN VOICE_ALLOWED_NUMBERS; do
    check "leadpulse-worker has $var" "redeploy the worker with the voice env (step 11.6)" test -n "$(env_of "$WORKER_JSON" "$var")"
  done
  check "worker VOICE_MODE=twilio" "redeploy the worker with VOICE_MODE=twilio" test "$(env_of "$WORKER_JSON" VOICE_MODE)" = twilio
  check "worker VOICE_BASE_URL matches the voice service" "use the same VOICE_BASE_URL on every service" \
    is_one_of "$(env_of "$WORKER_JSON" VOICE_BASE_URL)" "${VOICE_URLS:-none}"
  check "API VOICE_MODE=twilio (the console shows the phone field)" \
    "gcloud run services update leadpulse-api --region $REGION --update-env-vars=VOICE_MODE=twilio" \
    test "$(env_of "$API_JSON" VOICE_MODE)" = twilio
  VOICE_SA="leadpulse-voice@$PROJECT.iam.gserviceaccount.com"
  check "leadpulse-voice may use Vertex AI (Gemini Live)" \
    "gcloud projects add-iam-policy-binding $PROJECT --member=serviceAccount:$VOICE_SA --role=roles/aiplatform.user --condition=None" \
    has_binding "$PROJECT_POLICY" roles/aiplatform.user "serviceAccount:$VOICE_SA"
fi

# --- summary ----------------------------------------------------------------------------------
printf '\n%d passed, %d warnings, %d failed\n' "$PASSED" "$WARNED" "$FAILED"
[ "$FAILED" = 0 ]
