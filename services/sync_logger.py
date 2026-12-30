#!/usr/bin/env python3
"""
DragonCP Sync Logger
Provides enhanced logging with service/notification/transfer tracking for series/anime sync
"""

import logging
from typing import Optional


logger = logging.getLogger("dragoncp.services.sync_logger")


def log_sync(service: str, message: str, icon: Optional[str] = "📋", 
             notification_id: Optional[str] = None, transfer_id: Optional[str] = None, 
             indent: int = 0, level: int = logging.INFO):
    """
    Enhanced logging for series/anime sync with ID tracking
    
    Args:
        service: Service name (e.g., "AutoSyncScheduler", "WebhookService")
        message: Log message
        icon: Emoji icon for visual identification
        notification_id: Optional notification ID (shows full ID)
        transfer_id: Optional transfer ID (shows full ID)
        indent: Number of spaces to indent (for hierarchical logs)
    
    Example:
        log_sync("AutoSyncScheduler", "Scheduled auto-sync", icon="📅", 
                 notification_id="tvshows_267_s1_ef76577")
        Output: 📅 [AutoSyncScheduler] [notification_id:tvshows_267_s1_ef76577] > Scheduled auto-sync
    """
    if icon is None:
        icon = "📋"

    # Build ID string with FULL IDs for database queries
    ids = []
    if notification_id:
        ids.append(f"notification_id:{notification_id}")
    if transfer_id:
        ids.append(f"transfer_id:{transfer_id}")
    
    id_str = f"[{']['.join(ids)}]" if ids else ""
    
    # Build final log message
    indent_str = "   " * indent
    service_str = f"[{service}]"
    separator = " >" if id_str else ">"
    
    logger.log(level, f"{icon} {service_str} {id_str}{separator} {indent_str}{message}")
