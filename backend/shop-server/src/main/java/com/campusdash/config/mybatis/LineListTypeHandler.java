package com.campusdash.config.mybatis;

import com.campusdash.entity.commerce.QuoteLine;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.apache.ibatis.type.BaseTypeHandler;
import org.apache.ibatis.type.JdbcType;
import java.sql.*;
import java.util.List;

/** 报价商品快照与 items_json 列之间的映射。 */
public class LineListTypeHandler extends BaseTypeHandler<List<QuoteLine>> {
    private static final ObjectMapper JSON = new ObjectMapper();
    @Override public void setNonNullParameter(PreparedStatement ps, int i, List<QuoteLine> value, JdbcType type) throws SQLException {
        try { ps.setString(i, JSON.writeValueAsString(value)); }
        catch (java.io.IOException error) { throw new SQLException("报价快照序列化失败", error); }
    }
    private List<QuoteLine> read(String value) throws SQLException {
        if (value == null) return null;
        try { return JSON.readValue(value, new TypeReference<List<QuoteLine>>() {}); }
        catch (java.io.IOException error) { throw new SQLException("报价快照反序列化失败", error); }
    }
    @Override public List<QuoteLine> getNullableResult(ResultSet rs, String name) throws SQLException { return read(rs.getString(name)); }
    @Override public List<QuoteLine> getNullableResult(ResultSet rs, int index) throws SQLException { return read(rs.getString(index)); }
    @Override public List<QuoteLine> getNullableResult(CallableStatement cs, int index) throws SQLException { return read(cs.getString(index)); }
}
