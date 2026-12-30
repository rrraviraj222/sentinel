# Sentinel - RCA Management System

**Sentinel** is an AI-powered incident investigation copilot. When something breaks in production, Sentinel automatically investigates by gathering evidence from logs, metrics, code changes, and infrastructure—then generates a detailed Root Cause Analysis (RCA) report explaining exactly what went wrong and why.

## What It Does

- **Automatic Investigation**: No more manual hunting through logs. Sentinel asks the right questions and finds the answers
- **Multi-Source Evidence**: Pulls data from GCP logs, Kubernetes events, GitLab deployments, and performance metrics  
- **AI-Powered Analysis**: Connects the dots across infrastructure, code, and deployment changes to identify root causes
- **Clear Reports**: Generates structured RCA reports with confidence scores and recommended fixes

## Who Uses It

- On-call engineers responding to incidents
- SREs investigating performance degradation
- Ops teams doing post-mortems
- Anyone who needs to quickly understand what broke and why

---

## Getting Started (5 Minutes)

### 1. Install

```bash
python -m venv venv && venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

### 2. Connect to Your Cloud Services

```bash
gimme-aws-creds --profile bedrock
gcloud auth application-default login
aws eks update-kubeconfig --name <cluster> --region <region>
```

### 3. Initialize Your Data

```bash
python scripts/setup_fresh.py
```

### 4. Launch

```bash
venv\Scripts\streamlit run incident_app.py
```

Open `http://localhost:8501` in your browser.

---

## How to Use

### First Time: Register Your Services

1. Click **⚙️ Service Config** in the sidebar
2. Select your namespace (e.g., `production`)
3. For each service, fill in:
   - **GCP Names**: How the service appears in logs (e.g., `order-service-production`)
   - **GitLab Service**: Repository name in your Git service map
   - **GitLab CI/CD**: Deployment repository name

Click **Discover Services** to auto-populate from Kubernetes, or manually add services with the **+ Add Service** button.

### Investigate an Incident

1. **Ask a question** in the chat box:
   - "Why is order-service slow?"
   - "Show me recent errors in production"
   - "What changed in the last deployment?"

2. **Sentinel investigates**:
   - Checks Kubernetes pod logs and events
   - Pulls recent error logs from GCP
   - Looks at recent code changes and deployments
   - Correlates events to find patterns

3. **Review the results**:
   - Structured findings with confidence levels
   - Evidence sources (which logs/metrics it used)
   - Recommended actions

### Give Feedback

Found a bug or have an idea? Click **💬 Feedback** in the sidebar.

- **Bug Report**: Copy the Investigation ID badge (🔍) and tell us what you expected
- **Feature Idea**: Suggest a feature that would help
- **General Feedback**: Share your thoughts

All feedback is completely anonymous.

---

## Configuration

### Required Environment Variables

Create a `.env` file with:

```bash
AWS_REGION=eu-west-1
BEDROCK_MODEL_ID=<your-bedrock-model-arn>
GCP_PROJECTS=your-gcp-project-id
DEFAULT_NAMESPACE=production
GITLAB_TOKEN=glpat-xxxx
S3_LOG_BUCKET=my-s3-log-bucket
S3_LOG_REGION=eu-west-1
```

### Optional

```bash
USER_TIMEZONE=Asia/Kolkata
GITLAB_GROUP_URL=https://gitlab.com/your-org/your-group
```

---

## Investigation ID

Each investigation gets a unique ID badge displayed in the chat:

```
Investigation ID: a1b2c3d4
```

Use this ID when reporting bugs—it helps us find everything we need to debug your issue.

---

## How It Works (Under the Hood)

### Two Investigation Modes

**Quick Answer Mode**: For simple questions like "show pods" or "recent errors"
- Sentinel fetches data directly without heavy processing
- Returns results in seconds

**Full Investigation Mode**: For complex questions like "why is my service slow?"
- Sentinel gathers evidence from multiple sources (K8s logs, GCP logs, deployments, metrics)
- AI analyzes patterns and correlations
- Generates structured RCA with confidence scoring
- Can ask for more evidence if needed

### Service Registry (Your Service Map)

All your service configurations are saved in `data/service_registry.json`. When you edit via the UI, changes are automatically backed up to S3, so your setup survives app restarts.

### Session Storage

Your chat history is automatically saved and synced to the cloud. You can close the app anytime and come back to your sessions later.

---

## Troubleshooting

| Problem | Solution |
|---------|----------|
| "No pods found" | Check the namespace in Service Config. Services need to be registered with at least one Kubernetes deployment. |
| "No logs found" | Add GCP Names in Service Config. Sentinel uses these to query Cloud Logging. |
| "Token expired" | Run `gimme-aws-creds --profile bedrock` to refresh AWS credentials |
| "K8s 401 Unauthorized" | Run `aws eks update-kubeconfig --name <cluster> --region <region>` to update your kubeconfig |
| Empty metrics | Check the metric profile in Service Config UI. Verify GMP queries are valid. |
| GitLab 401 | Verify `GITLAB_TOKEN` in `.env` is correct and has access to your repositories |

---

## Useful Commands

```bash
# Rebuild service registry from scratch
python scripts/setup_fresh.py

# Clean all cached data
python scripts/clean_slate.py

# Check for code issues
python scripts/compile_check.py

# Run tests
python -m pytest tests/
```

---

## Limitations to Know

- **Metrics**: Only available for the last 30 days (retention window)
- **K8s Logs**: Lost after pod rescheduling (ephemeral)
- **GitLab**: May return partial results if rate limited
- **Large Services**: If a service generates huge volumes of logs, analysis may be truncated due to AI token limits
- **GCP Names**: If not configured, Sentinel falls back to pod name matching (less accurate)

---

## Support & Feedback

### Report a Bug

1. Copy the Investigation ID from the badge (🔍)
2. Click **💬 Feedback** in the sidebar
3. Paste the ID and tell us what you expected
4. Send!

### Feature Requests

Use the **💬 Feedback** button and select "Feature idea". All feedback is anonymous.

---

## Deployment & Updates

The app is deployed automatically when code is pushed to `main`. 

- Use commit message `fix: ...` for bug fixes (patch release)
- Use commit message `feat: ...` for new features (minor release)

Your service configurations are preserved during deployments thanks to S3 backup.

---

## Recent Changes

### v2.1
- Each investigation now has a unique ID badge for easy tracking
- Simplified feedback form—just copy the investigation ID and tell us what you expected
- Chat history now syncs to the cloud automatically
