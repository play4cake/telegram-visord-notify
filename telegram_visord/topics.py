"""EN: Chat topic (forum thread) by service: six topics, everything else goes to General.

  A client may set the topic itself (field «topic»), otherwise it is taken from the table below by service name;
  an unknown service -> INFRA. The thread number comes from TV_TOPIC_<TOPIC>; a topic missing from the settings
  (topics not enabled in the chat) -> General.
RU: Тема чата (ветка форума) по службе: шесть тем, всё остальное уходит в General.

  Клиент может указать тему сам (поле «topic»), иначе она берётся из таблицы ниже по имени службы;
  неизвестная служба -> INFRA. Номер ветки берётся из TV_TOPIC_<ТЕМА>; темы нет в настройках
  (темы в чате не включены) -> General.
"""

TOPICS = ("INFRA", "SECURITY", "HARDWARE", "GITHUB", "NEXTCLOUD", "JOBS")

# EN: Services not listed here go to INFRA.
# RU: Службы, которых здесь нет, попадают в INFRA.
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
