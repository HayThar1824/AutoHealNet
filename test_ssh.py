import paramiko

ip = "192.168.136.10"
user = "admin"
pw = "admin123"

client = paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

# Paramiko supports older Cisco KEX in most cases
client.connect(ip, username=user, password=pw, look_for_keys=False, allow_agent=False)

stdin, stdout, stderr = client.exec_command("show ip interface brief")
print(stdout.read().decode(errors="ignore"))
print(stderr.read().decode(errors="ignore"))

client.close()