pipeline {
    agent any

    stages {
        stage('Checkout') {
            steps {
                checkout scm
            }
        }

        stage('Python Setup') {
            steps {
                bat 'python --version'
                bat 'python -m venv .venv'
            }
        }

        stage('Install Dependencies') {
            steps {
                bat '.venv\\Scripts\\python.exe -m pip install --upgrade pip'
                bat '.venv\\Scripts\\python.exe -m pip install -r requirements.txt'
                bat '.venv\\Scripts\\python.exe -m pip install pytest pytest-cov'
            }
        }

        stage('Unit Tests') {
            steps {
                bat '.venv\\Scripts\\python.exe -m pytest tests/ -v'
            }
        }

        stage('Coverage') {
            steps {
                bat '.venv\\Scripts\\python.exe -m pytest tests/ --cov=. --cov-report=xml --cov-report=term'
            }
        }

        stage('Docker Build') {
            steps {
                bat 'docker build -t facebook-langgraph-guardrails:latest .'
            }
        }
    }
}