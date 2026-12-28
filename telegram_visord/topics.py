"""Chat topic (forum thread) by service: six topics, everything else goes to General.

A client may set the topic itself (field «topic»), otherwise it is taken from the table below by service name;
an unknown service -> INFRA. The thread number comes from TV_TOPIC_<TOPIC>; a topic missing from the settings
(topics not enabled in the chat) -> General.
"""

TOPICS = ("INFRA", "SECURITY", "HARDWARE", "GITHUB", "NEXTCLOUD", "JOBS")

# Services not listed here go to INFRA.
BY_SERVICE = {
    "wazuh": "SECURITY",
    "hw-error-notify": "HARDWARE",
    "desktop-hdd-stats": "HARDWARE",
    "snapd-daily-cleaner": "HARDWARE",
    "github-notify": "GITHUB",
    "nextcloud-notify": "NEXTCLOUD",
    "jobs-feed": "JOBS",
}


def topic_for(service, requested=None):
    if requested:
        return requested
    return BY_SERVICE.get(service, "INFRA")


def thread_id(topics_cfg, topic):
    return topics_cfg.get(topic)
