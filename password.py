"""
Help users reset their passwords by generating a hashed version of a given password 
using the Werkzeug library. 
This script demonstrates how to securely hash a password 
for storage in a database, ensuring that the original 
password is not stored in plain text.

"""

from werkzeug.security import generate_password_hash

password = "Aladi03"
password_hash = generate_password_hash(password)
print(f"Password: {password}")
print(f"Password Hash: {password_hash}")

