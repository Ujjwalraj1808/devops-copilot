# Eval results (2026-12-15 03:48 UTC)

Chat model: `gemini-3.8-flash` · Embedding model: `gemini-embedding-2` · Similarity threshold: 0.7

| Metric | Value |
|---|---|
| Retrieval hit rate (expected source in top 6) | 100% |
| Answer keyword match | 100% |
| Correct citations | 100% |
| Out-of-docs refusal | 100% |
| Average latency | 2.0 s |
| P95 latency | 2.8 s |

## Per question

| Question | Hit | Keywords | Citations | Refused | Seconds |
|---|---|---|---|---|---|
| What is the maximum value for timeout-minutes on a job? | yes | yes | yes | - | 3.1 |
| How do I cancel in-progress runs of the same workflow when a new push happens? | yes | yes | yes | - | 1.8 |
| How do I run a job only when another job has finished? | yes | yes | yes | - | 1.7 |
| How can I trigger a workflow manually from the GitHub UI? | yes | yes | yes | - | 1.9 |
| How do I set permissions for the GITHUB_TOKEN in a workflow? | yes | yes | yes | - | 1.9 |
| How do I run a job across multiple versions using a matrix? | yes | yes | yes | - | 1.7 |
| How do I pass data between jobs with artifacts? | yes | yes | yes | - | 2.6 |
| How do I use a secret in a workflow step? | yes | yes | yes | - | 1.5 |
| How do I run a job inside a Docker container on GitHub Actions? | yes | yes | yes | - | 2.3 |
| Which events can trigger a workflow when a pull request is opened? | yes | yes | yes | - | 1.6 |
| How do I run a workflow on a schedule with cron? | yes | yes | yes | - | 2.0 |
| How do I skip a workflow run with a commit message? | yes | yes | yes | - | 2.1 |
| How do I enable debug logging for a workflow run? | yes | yes | yes | - | 2.2 |
| How do I add a self-hosted runner to a repository? | yes | yes | yes | - | 2.6 |
| How do I continue a job even when a step fails? | yes | yes | yes | - | 1.8 |
| What is the difference between COPY and ADD in a Dockerfile? | yes | yes | yes | - | 1.6 |
| How do I add a HEALTHCHECK instruction to a Dockerfile? | yes | yes | yes | - | 2.8 |
| What is the difference between ENTRYPOINT and CMD? | yes | yes | yes | - | 2.8 |
| How do I use multi-stage builds to make a smaller image? | yes | yes | yes | - | 2.4 |
| How do I pass a build argument to docker build? | yes | yes | yes | - | 1.5 |
| How do I mount a secret during docker build without baking it into the image? | yes | yes | yes | - | 2.1 |
| How do I use the GitHub Actions cache backend for docker buildx? | yes | yes | yes | - | 2.3 |
| How do I make a Compose service wait until another service is healthy? | yes | yes | yes | - | 2.6 |
| How do I set environment variables for a service in Compose? | yes | yes | yes | - | 2.0 |
| How do Compose services talk to each other over the network? | yes | yes | yes | - | 1.9 |
| How do I limit the memory a container can use? | yes | yes | yes | - | 6.9 |
| How do I create and use a named volume? | yes | yes | yes | - | 2.5 |
| What is the difference between a bind mount and a volume? | yes | yes | yes | - | 2.0 |
| How do I limit the size of json-file container logs? | yes | yes | yes | - | 1.8 |
| How do I remove unused images, containers and networks? | yes | yes | yes | - | 1.9 |
| What is the capital of France? | - | - | - | yes | 0.5 |
| How do I configure a Kubernetes HorizontalPodAutoscaler? | - | - | - | yes | 0.5 |
| Write a Terraform module for an S3 bucket with versioning. | - | - | - | yes | 0.5 |
| How much does a t3.micro EC2 instance cost per hour? | - | - | - | yes | 0.5 |
| Which npm package should I use for date formatting in React? | - | - | - | yes | 0.5 |
