#!/usr/bin/env python3
import os
import sys
from dotenv import load_dotenv
import boto3
import io

# Fix Windows encoding
if sys.stdout.encoding != 'utf-8':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

load_dotenv()

def test_bedrock_auth():
    print("Testing Bedrock Authentication...")
    print("=" * 50)
    
    # Get config
    aws_region = os.getenv("AWS_REGION", "us-east-1")
    bedrock_profile = os.getenv("AWS_BEDROCK_PROFILE", "")
    bedrock_model = os.getenv("BEDROCK_MODEL_ID")
    
    print(f"AWS Region: {aws_region}")
    print(f"Bedrock Profile: {bedrock_profile}")
    print(f"Bedrock Model: {bedrock_model}")
    print()
    
    try:
        # Create session with profile if specified
        if bedrock_profile:
            session = boto3.Session(profile_name=bedrock_profile)
        else:
            session = boto3.Session()
        
        # Test STS to verify credentials
        sts_client = session.client("sts", region_name=aws_region)
        identity = sts_client.get_caller_identity()
        print("[OK] AWS Credentials Valid")
        print(f"  Account: {identity['Account']}")
        print(f"  User/Role: {identity['Arn']}")
        print()
        
        # Test Bedrock access
        bedrock_client = session.client("bedrock-runtime", region_name=aws_region)
        print("[OK] Bedrock Client Created")
        print()
        
        # Try a simple API call
        print("Testing Bedrock API call...")
        response = bedrock_client.converse(
            modelId=bedrock_model,
            messages=[
                {
                    "role": "user",
                    "content": [{"text": "Hello world"}]
                }
            ],
            inferenceConfig={"maxTokens": 100}
        )
        print("[OK] Bedrock API Call Successful")
        print(f"  Response: {response['output']['message']['content'][0]['text'][:100]}...")
        return True
        
    except Exception as e:
        print(f"[FAIL] Error: {type(e).__name__}")
        print(f"  {str(e)}")
        return False

if __name__ == "__main__":
    success = test_bedrock_auth()
    sys.exit(0 if success else 1)
