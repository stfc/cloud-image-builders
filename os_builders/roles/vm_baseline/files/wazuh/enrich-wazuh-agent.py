#!/usr/bin/python3

import os
import subprocess
import socket
import json
import xml.etree.ElementTree
import pathlib


source = "/var/ossec/etc/ossec.template"
destination = "/var/ossec/etc/ossec.conf"
extra_config_dir = "/var/ossec/etc/extra/"


def dict_to_xml(tag, d):

    elem = xml.etree.ElementTree.Element(tag)
    for key, val in d.items():
        # create an Element
        # class object
        child = xml.etree.ElementTree.Element(key)
        child.text = str(val)
        elem.append(child)

    return elem


def _run_command(command: str) -> str:
    try:
        output = subprocess.check_output(command, shell=True, stderr=subprocess.STDOUT)
        return output.decode("utf-8").strip()
    except subprocess.CalledProcessError as e:
        print(f"Command '{command}' failed with exit code {e.returncode}")
        raise RuntimeError(f"{e.output.decode('utf-8')}")


# Open template config file
with open(source) as sourcefile:
    ossec_string = sourcefile.read()

# initialise data structures
labels_conf = {}
logfiles_conf = []
fim_conf = []
sca_conf = []
commands_conf = []
active_responses_conf = []
groups_conf = []
wodles_conf = {}

# Load in any additional config
for extra_config_file in pathlib.Path(extra_config_dir).glob("*.json"):
    print(extra_config_file)
    with open(extra_config_file) as extra_config_json:
        extra_config = json.load(extra_config_json)
    labels_conf.update(extra_config.get("labels", {}))
    wodles_conf.update(extra_config.get("wodles", {}))
    logfiles_conf.extend(extra_config.get("logfiles", []))
    fim_conf.extend(extra_config.get("file_integrity_monitoring", []))
    sca_conf.extend(extra_config.get("security_config_assessments", []))
    commands_conf.extend(extra_config.get("commands", []))
    active_responses_conf.extend(extra_config.get("active_responses", []))
    groups_conf.extend(extra_config.get("groups", []))

ossec_conf = xml.etree.ElementTree.parse(source)
ossec_xml = ossec_conf.getroot()

agent_hostname = socket.getfqdn()

# Check if the host is an OpenStack VM, exit if not
if not os.path.exists("/usr/bin/cloud-init"):
    if "status: done" not in _run_command("cloud-init status -w"):
        print("Cloud-init status is not 'status: done', assuming is not an OpenStack VM")
        os.exit(0)

# https://docs.cloud-init.io/en/19.3/topics/instancedata.html
# These fields are sensitive, so we need to escalate using the whitelisted command
v1_data = json.loads(_run_command("sudo -n cloud-init query v1"))
cloud_init_metadata = {
    "uuid": v1_data.get("instance_id"),
    "hostname": v1_data.get("local_hostname"),
    "distro": v1_data.get("distro", "unknown"),
    "distro_version": v1_data.get("distro_version", "unknown"),
}

# Openstack specific fields not available on generic cloud-init metadata yet
ds_data = json.loads(_run_command("sudo -n cloud-init query ds"))
instance_data = {
    "instance-type": ds_data.get("instance-type"),
    "project_id": ds_data.get("meta_data").get("project_id"),
}

openstack_metadata = {**cloud_init_metadata, **instance_data}

for vm_attr, vm_value in openstack_metadata.items():
    labels_conf["openstack." + vm_attr] = vm_value

# Append the VM UUID so we can uniquely identify the VM in Wazuh
agent_hostname = agent_hostname + "-" + openstack_metadata["uuid"]


if os.path.exists("/etc/ccm.conf"):
    print("Is Quattor Managed")
    # Get aquilon personality from profile
    p = subprocess.Popen(
        ["/usr/sbin/ccm", "/system/personality/name"], bufsize=1, stdout=subprocess.PIPE
    )
    personality = p.communicate()
    # Remove cruft from string
    personality = (
        str(personality[0])
        .replace('b"$ name : ', "")
        .replace("'\\n\\n\"", '"')
        .replace("'", '"')
    )
    # Format as XML and merge into Labels XML - probably a better way of doing this but hayho
    labels_conf["aq.personality"] = personality


# Commands for use with Active Responses
for command_item in commands_conf:
    new_command = dict_to_xml("command", command_item)
    ossec_xml.append(new_command)

# Log Files
for logfile_item in logfiles_conf:
    new_logfile = dict_to_xml("localfile", logfile_item)
    ossec_xml.append(new_logfile)

# Security Configuration Assessments
for sca_item in sca_conf:
    new_sca = dict_to_xml("sca", sca_item)
    ossec_xml.append(new_sca)

# Active Response
for activeresponse_item in active_responses_conf:
    new_activeresponse = dict_to_xml("active-response", activeresponse_item)
    ossec_xml.append(new_activeresponse)

# File Integrity monitoring
for fim_item in fim_conf:
    new_fim = dict_to_xml("syscheck", fim_item)
    ossec_xml.append(new_fim)

# Labels
for key, value in labels_conf.items():
    new_label = xml.etree.ElementTree.SubElement(ossec_xml.find("labels"), "label")
    new_label.text = value
    new_label.attrib["key"] = key
# labels_xml = ossec_xml.find('labels')

# Wodles
for wodle_key, wodle_item in wodles_conf.items():
    new_wodle = dict_to_xml("wodle", wodle_item)
    new_wodle.set("name", wodle_key)
    ossec_xml.append(new_wodle)

# Hostname and Groups setup
client_update = ossec_xml.find("client").find("enrollment")
groups_update = xml.etree.ElementTree.SubElement(client_update, "enrollment")
group_seperator = ","
groups_update.tag = "groups"
groups_update.text = group_seperator.join(groups_conf)
hostname_update = xml.etree.ElementTree.SubElement(client_update, "enrollment")
hostname_update.tag = "agent_name"
hostname_update.text = agent_hostname

try:
    # Pretty print the XML so things go onto new lines and are indented. This is only available in Python 3.9+
    xml.etree.ElementTree.indent(ossec_xml, space="    ")
except AttributeError:
    pass  # Fall back to flat XML on Python < 3.9

ossec_conf.write(destination)
