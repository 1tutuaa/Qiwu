package com.campusdash.config.mybatis;

import com.campusdash.common.Money;
import org.apache.ibatis.type.BaseTypeHandler;
import org.apache.ibatis.type.JdbcType;
import java.sql.*;

/** Money 与 BIGINT 分之间的精确转换。 */
public class MoneyTypeHandler extends BaseTypeHandler<Money> {
    @Override public void setNonNullParameter(PreparedStatement ps, int i, Money value, JdbcType type) throws SQLException {
        ps.setLong(i, value.cents());
    }
    @Override public Money getNullableResult(ResultSet rs, String name) throws SQLException {
        long value = rs.getLong(name); return rs.wasNull() ? null : Money.ofCents(value);
    }
    @Override public Money getNullableResult(ResultSet rs, int index) throws SQLException {
        long value = rs.getLong(index); return rs.wasNull() ? null : Money.ofCents(value);
    }
    @Override public Money getNullableResult(CallableStatement cs, int index) throws SQLException {
        long value = cs.getLong(index); return cs.wasNull() ? null : Money.ofCents(value);
    }
}
