
import os
import json
import getpass
import uuid
from pathlib import Path

from eth_account import Account

# 1. Get your Private Key (Secret Key)
private_key = getpass.getpass("Enter your Secret Key (0x...): ")

# 2. Get the password to lock the keystore
password = getpass.getpass("Set a password to encrypt this keystore: ")
confirm_password = getpass.getpass("Confirm password: ")

if password != confirm_password:
    print("Passwords do not match. Execution stopped.")
    exit()

# 3. Create the encrypted data
keystore_data = Account.encrypt(private_key, password)

# 4. Save to your MacBook home path
script_dir = Path(__file__).parent
root_dir = script_dir.parent.parent
file_name = os.path.join(root_dir, "keystore", f"{uuid.uuid4()}.json")
os.makedirs(os.path.dirname(file_name), exist_ok=True)

with open(file_name, "w") as f:
    json.dump(keystore_data, f)

print(f"\nSuccess! Keystore saved as {file_name}")