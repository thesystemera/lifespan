_instances = {}

def set_instance(name, obj):
    _instances[name] = obj

def get_instance(name):
    return _instances.get(name)