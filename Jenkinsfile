// ClauseGuard Declarative CI/CD Pipeline
//
// Required Jenkins Credentials (configure in Manage Jenkins -> Credentials):
//   1. 'aws-ecr'     -> AWS Credentials (IAM user/role with AmazonEC2ContainerRegistryPowerUser)
//   2. 'ec2-ssh-key' -> SSH Username with private key (e.g. username 'ubuntu' or 'ec2-user')
//
// GitHub Webhook Note:
//   To trigger this pipeline automatically on every git push:
//   1. Install the Jenkins "GitHub" plugin and keep `triggers { githubPush() }` enabled below.
//   2. In your GitHub repo -> Settings -> Webhooks -> Add webhook:
//        Payload URL : http://<JENKINS_PUBLIC_HOST>:8080/github-webhook/
//        Content type: application/json
//        Events      : Just the push event.
//   3. In the Jenkins Pipeline job config, enable "GitHub hook trigger for GITScm polling".

pipeline {
    agent any

    triggers {
        githubPush()
    }

    options {
        timestamps()
        disableConcurrentBuilds()
        buildDiscarder(logRotator(numToKeepStr: '10'))
    }

    environment {
        // Replace placeholders or override these in Jenkins global / folder environment variables.
        AWS_REGION          = 'ap-south-1'
        AWS_ACCOUNT_ID      = '442123849331'
        ECR_REPO            = 'clauseguard'
        ECR_REGISTRY        = "${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"
        IMAGE_TAG           = "${env.BUILD_NUMBER}"
        IMAGE_URI           = "${ECR_REGISTRY}/${ECR_REPO}:${IMAGE_TAG}"
        IMAGE_LATEST        = "${ECR_REGISTRY}/${ECR_REPO}:latest"

        // Target EC2 deployment settings
        EC2_HOST            = '<3.111.39.111>'
        EC2_USER            = 'ubuntu'
        CONTAINER_NAME      = 'clauseguard'

        // Runtime config passed to the EC2 container (data lives in S3 + DynamoDB)
        S3_BUCKET           = 'clauseguard-contracts-rutuja-2026'
        DDB_CONTRACTS_TABLE = 'clauseguard-contracts'
        DDB_NOTES_TABLE     = 'clauseguard-notes'
        GEMINI_MODEL        = 'gemini-2.0-flash'
        SSM_GEMINI_PARAM    = '/clauseguard/gemini-api-key'
    }

    stages {
        stage('Checkout') {
            steps {
                checkout scm
            }
        }

        stage('Install and Test') {
            steps {
                sh '''
                    set -e
                    python3 -m venv .venv
                    .venv/bin/pip install --upgrade pip
                    .venv/bin/pip install -r requirements.txt
                    .venv/bin/python -m pytest -v
                '''
            }
        }

        stage('Docker Build') {
            steps {
                sh '''
                    set -e
                    docker build -t "${IMAGE_URI}" -t "${IMAGE_LATEST}" .
                '''
            }
        }

        stage('Push to ECR') {
            steps {
                withCredentials([[
                    $class: 'AmazonWebServicesCredentialsBinding',
                    credentialsId: 'aws-ecr',
                    accessKeyVariable: 'AWS_ACCESS_KEY_ID',
                    secretKeyVariable: 'AWS_SECRET_ACCESS_KEY'
                ]]) {
                    sh '''
                        set -e
                        aws ecr get-login-password --region "${AWS_REGION}" \
                            | docker login --username AWS --password-stdin "${ECR_REGISTRY}"
                        docker push "${IMAGE_URI}"
                        docker push "${IMAGE_LATEST}"
                    '''
                }
            }
        }
        stage('Deploy to EC2') {
            steps {
                withCredentials([file(credentialsId: 'ec2-key-file', variable: 'KEY')]) {
                    sh '''
                        set -e
                        ssh -i "$KEY" -o StrictHostKeyChecking=accept-new "${EC2_USER}@${EC2_HOST}" bash -s <<EOF
                            set -euo pipefail

                            # Authenticate EC2 Docker to ECR using the EC2 IAM role
                            aws ecr get-login-password --region "${AWS_REGION}" \
                                | docker login --username AWS --password-stdin "${ECR_REGISTRY}"

                            docker pull "${IMAGE_URI}"

                            # Stop and remove the previous container if present
                            docker stop "${CONTAINER_NAME}" 2>/dev/null || true
                            docker rm "${CONTAINER_NAME}" 2>/dev/null || true

                            # Fetch Gemini API key securely from SSM Parameter Store without echoing it
                            set +x
                            GEMINI_KEY=\\$(aws ssm get-parameter \
                                --region "${AWS_REGION}" \
                                --name "${SSM_GEMINI_PARAM}" \
                                --with-decryption \
                                --query 'Parameter.Value' \
                                --output text)

                            docker run -d \
                                --name "${CONTAINER_NAME}" \
                                --restart unless-stopped \
                                -p 8000:8000 \
                                -e STORAGE_BACKEND=aws \
                                -e AWS_REGION="${AWS_REGION}" \
                                -e S3_BUCKET="${S3_BUCKET}" \
                                -e DDB_CONTRACTS_TABLE="${DDB_CONTRACTS_TABLE}" \
                                -e DDB_NOTES_TABLE="${DDB_NOTES_TABLE}" \
                                -e GEMINI_MODEL="${GEMINI_MODEL}" \
                                -e GEMINI_API_KEY="\\${GEMINI_KEY}" \
                                "${IMAGE_URI}"
                            unset GEMINI_KEY

                            # Verify /health responds 200 OK
                            for i in 1 2 3 4 5 6 7 8 9 10; do
                                if curl -sf http://127.0.0.1:8000/health; then
                                    echo ""
                                    echo "Deployment healthy."
                                    exit 0
                                fi
                                sleep 2
                            done
                            echo "Health check failed after deployment." >&2
                            docker logs --tail 50 "${CONTAINER_NAME}" || true
                            exit 1
EOF
                    '''
                }
            }
        }
    }

    post {
        always {
            sh 'docker image prune -f >/dev/null 2>&1 || true'
        }
    }
}
