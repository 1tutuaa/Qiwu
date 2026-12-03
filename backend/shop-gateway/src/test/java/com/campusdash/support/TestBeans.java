package com.campusdash.support;

import java.lang.reflect.Field;
import java.lang.reflect.InvocationTargetException;

/** Unit-test assembly for beans whose production dependencies use field injection. */
public final class TestBeans {
    private TestBeans() {}

    public static <T> T create(Class<T> type, String[] fields, Object... values) {
        if (fields.length != values.length)
            throw new IllegalArgumentException("Field/value mismatch");
        try {
            var constructor = type.getDeclaredConstructor();
            constructor.setAccessible(true);
            T bean = constructor.newInstance();
            for (int i = 0; i < fields.length; i++) {
                Field field = type.getDeclaredField(fields[i]);
                field.setAccessible(true);
                field.set(bean, values[i]);
            }
            try {
                var initialize = type.getDeclaredMethod("initializeDependencies");
                initialize.setAccessible(true);
                initialize.invoke(bean);
            } catch (NoSuchMethodException ignored) {
                // Simple beans need no derived-state initialization.
            }
            return bean;
        } catch (InvocationTargetException e) {
            if (e.getCause() instanceof RuntimeException runtime) throw runtime;
            throw new AssertionError(e.getCause());
        } catch (ReflectiveOperationException e) {
            throw new AssertionError(e);
        }
    }

    public static void setField(Object bean, String name, Object value) {
        for (Class<?> current = bean.getClass();
                current != null;
                current = current.getSuperclass()) {
            try {
                Field field = current.getDeclaredField(name);
                field.setAccessible(true);
                field.set(bean, value);
                return;
            } catch (NoSuchFieldException ignored) {
                // Search the superclass for test subclasses that override one behavior.
            } catch (IllegalAccessException e) {
                throw new AssertionError(e);
            }
        }
        throw new AssertionError("Unknown field: " + name);
    }
}
