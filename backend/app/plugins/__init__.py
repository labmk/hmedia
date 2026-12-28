import os
import importlib.util
import sys
from typing import Dict, List, Any, Optional
from pathlib import Path

from app.config import settings
from app.logging import get_logger

log = get_logger("hmedia.plugins")


# The version of the interface PluginBase defines. Bump the major when an
# existing plugin would have to change to keep working; bump the minor when
# something is added that old plugins can ignore.
PLUGIN_API_VERSION = "1.0"


class PluginApiMismatch(Exception):
    """A plugin declares a required_api_version this host cannot satisfy."""


def api_version_compatible(required: str, provided: str = PLUGIN_API_VERSION) -> bool:
    """Same major, and the host's minor is at least the plugin's.

    `required_api_version` was declared on PluginBase and read by nothing, so
    TC-3.3.1 ("a plugin declaring an incompatible API version is not loaded")
    could not pass - an incompatible plugin was loaded like any other and
    failed later, somewhere else, for a reason that did not name the cause.
    """
    def parse(v: str) -> tuple:
        parts = str(v).strip().split(".")
        try:
            return int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
        except (ValueError, IndexError):
            raise PluginApiMismatch(f"unparseable API version {v!r}")

    req_major, req_minor = parse(required)
    got_major, got_minor = parse(provided)
    if req_major != got_major:
        return False
    return got_minor >= req_minor


class PluginBase:
    """Base class for all plugins"""
    
    def __init__(self):
        self.name: str = "unknown"
        self.version: str = "0.0.0"
        self.description: str = ""
        self.required_api_version: str = "1.0"
    
    def setup(self, config: Dict[str, Any]) -> None:
        """Initialize plugin with configuration"""
        pass
    
    def register_routes(self, app) -> None:
        """Register FastAPI routes"""
        pass
    
    def start(self) -> None:
        """Start plugin background tasks"""
        pass
    
    def stop(self) -> None:
        """Stop plugin and cleanup"""
        pass


class PluginManager:
    """Manages plugin loading and lifecycle"""
    
    def __init__(self):
        self.plugins: Dict[str, PluginBase] = {}
        self.plugin_configs: Dict[str, Dict[str, Any]] = {}
    
    def load_plugins(self) -> None:
        """Load all plugins from the plugins directory"""
        plugins_dir = Path(settings.PLUGINS_DIR)
        if not plugins_dir.exists():
            os.makedirs(plugins_dir, exist_ok=True)
            return
        
        for plugin_dir in plugins_dir.iterdir():
            if plugin_dir.is_dir() and not plugin_dir.name.startswith("_"):
                self._load_plugin(plugin_dir)
    
    def _load_plugin(self, plugin_path: Path) -> None:
        """Load a single plugin from directory"""
        plugin_name = plugin_path.name
        main_file = plugin_path / "main.py"
        config_file = plugin_path / "config.json"
        
        if not main_file.exists():
            print(f"Plugin {plugin_name}: main.py not found, skipping")
            return
        
        try:
            # Load configuration.
            #
            # PLUGIN_CONFIG_DIR wins over the file beside the code. The code is
            # baked into the image so it is versioned with the app; the config
            # carries bot tokens and webhook secrets, which must not be. Without
            # this split the only way to configure a plugin was to mount over
            # the whole plugins directory, which SHADOWS the shipped code - so
            # mounting an empty host directory silently un-deployed every
            # plugin the image contained.
            config = {}
            override = None
            if settings.PLUGIN_CONFIG_DIR:
                override = Path(settings.PLUGIN_CONFIG_DIR) / f"{plugin_name}.json"
            import json
            if override and override.exists():
                with open(override, "r") as f:
                    config = json.load(f)
                log.info("plugin_config_from_override",
                         extra={"plugin": plugin_name, "path": str(override)})
            elif config_file.exists():
                with open(config_file, "r") as f:
                    config = json.load(f)
            
            # Load module
            spec = importlib.util.spec_from_file_location(
                f"plugins.{plugin_name}",
                str(main_file)
            )
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            
            # Find plugin class (assumes it's the only class inheriting from PluginBase)
            plugin_class = None
            for attr_name in dir(module):
                attr = getattr(module, attr_name)
                if (isinstance(attr, type) and 
                    issubclass(attr, PluginBase) and 
                    attr != PluginBase):
                    plugin_class = attr
                    break
            
            if not plugin_class:
                print(f"Plugin {plugin_name}: No PluginBase subclass found")
                return
            
            # Instantiate, then check the declared API version BEFORE setup():
            # setup() is where a plugin talks to the host, and running it under
            # an interface the plugin was not written for is the thing this
            # check exists to prevent.
            plugin = plugin_class()
            required = getattr(plugin, "required_api_version", PLUGIN_API_VERSION)
            if not api_version_compatible(required):
                log.warning("plugin_api_incompatible", extra={
                    "plugin": plugin_name,
                    "required_api_version": str(required),
                    "host_api_version": PLUGIN_API_VERSION,
                })
                print(
                    f"Plugin {plugin_name}: requires API version {required}, "
                    f"host provides {PLUGIN_API_VERSION} - not loaded"
                )
                return

            plugin.setup(config)
            
            self.plugins[plugin_name] = plugin
            self.plugin_configs[plugin_name] = config
            
            print(f"Plugin {plugin_name} v{plugin.version} loaded successfully")
            
        except Exception as e:
            log.warning("plugin_load_failed", extra={"plugin": plugin_name, "error": str(e)})
            print(f"Plugin {plugin_name} failed to load: {e}")
    
    def register_routes(self, app) -> None:
        """Register routes from all loaded plugins, AHEAD of the catch-all mount.

        Starlette matches routes in list order, and `main.py` mounts
        StaticFiles at "/" - which matches every path there is. That mount is
        added at import time and this runs in the lifespan, i.e. **after** it,
        so a plugin's routes were appended behind a catch-all and could never
        be reached.

        The symptom is the reason it survived: the mount serves GET and HEAD
        only, so a request to a plugin route came back **405 Method Not
        Allowed** - which reads like "wrong verb", not like "this route does
        not exist". Measured on the live instance: `POST
        /api/plugins/telegram/webhook` answered 405, exactly as a path nobody
        has ever defined does. No test caught it because every plugin test
        calls `handle_update` directly rather than over HTTP, and the one
        plugin that has routes had never been configured in production.

        So the mount is moved back to the end after the plugins have had their
        turn. Re-sorting rather than registering earlier, because plugins must
        still load after the database is up.
        """
        for plugin_name, plugin in self.plugins.items():
            try:
                plugin.register_routes(app)
                print(f"Plugin {plugin_name}: routes registered")
            except Exception as e:
                print(f"Plugin {plugin_name}: failed to register routes: {e}")
        self.ensure_catch_all_is_last(app)

    @staticmethod
    def ensure_catch_all_is_last(app) -> None:
        """Move any Mount on "/" to the end of the route list."""
        try:
            from starlette.routing import Mount
        except Exception:  # pragma: no cover - starlette is a hard dependency
            return
        routes = app.router.routes
        catch_all = [r for r in routes if isinstance(r, Mount) and r.path in ("", "/")]
        if not catch_all:
            return
        for r in catch_all:
            routes.remove(r)
        routes.extend(catch_all)
    
    def start_all(self) -> None:
        """Start all plugins"""
        for plugin_name, plugin in self.plugins.items():
            try:
                plugin.start()
                print(f"Plugin {plugin_name}: started")
            except Exception as e:
                print(f"Plugin {plugin_name}: failed to start: {e}")
    
    def unload_all(self) -> None:
        """Stop and unload all plugins"""
        for plugin_name, plugin in self.plugins.items():
            try:
                plugin.stop()
                print(f"Plugin {plugin_name}: stopped")
            except Exception as e:
                print(f"Plugin {plugin_name}: failed to stop: {e}")
        
        self.plugins.clear()
        self.plugin_configs.clear()
    
    def get_plugin(self, name: str) -> Optional[PluginBase]:
        """Get plugin by name"""
        return self.plugins.get(name)
    
    def list_plugins(self) -> List[Dict[str, Any]]:
        """List all loaded plugins"""
        return [
            {
                "name": name,
                "version": plugin.version,
                "description": plugin.description,
                "required_api_version": plugin.required_api_version,
                "api_version": PLUGIN_API_VERSION,
                "enabled": True
            }
            for name, plugin in self.plugins.items()
        ]


# Global plugin manager instance
plugin_manager = PluginManager()