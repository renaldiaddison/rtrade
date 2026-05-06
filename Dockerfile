# Use the official Python slim image for a smaller footprint
FROM python:3.11-slim

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH="/app/src"

# Set the working directory inside the container
WORKDIR /app

# Install system dependencies (if needed by underlying Python packages)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

# Copy only the requirements first, to leverage Docker run caching
COPY requirements.txt .
COPY constraints.txt .

# Install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt

# Copy the rest of the application
COPY . .

# Run the trading bot when the container launches
CMD ["python", "src/main.py"]
