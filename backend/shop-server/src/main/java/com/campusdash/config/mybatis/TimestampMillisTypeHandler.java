package com.campusdash.config.mybatis;

import org.apache.ibatis.type.BaseTypeHandler;
import org.apache.ibatis.type.JdbcType;
import java.sql.*;

/** DATETIME/TIMESTAMP 与接口使用的毫秒时间戳转换；仅在时间字段显式引用。 */
public class TimestampMillisTypeHandler extends BaseTypeHandler<Long> {
    @Override public void setNonNullParameter(PreparedStatement ps, int i, Long value, JdbcType type) throws SQLException {
        ps.setTimestamp(i, new Timestamp(value));
    }
    private Long millis(Timestamp value) { return value == null ? null : value.getTime(); }
    @Override public Long getNullableResult(ResultSet rs, String name) throws SQLException { return millis(rs.getTimestamp(name)); }
    @Override public Long getNullableResult(ResultSet rs, int index) throws SQLException { return millis(rs.getTimestamp(index)); }
    @Override public Long getNullableResult(CallableStatement cs, int index) throws SQLException { return millis(cs.getTimestamp(index)); }
}
